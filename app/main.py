"""Receipt → Spreadsheet: upload a receipt photo, get an expense row.

FastAPI backend. Design decisions worth knowing:
- Anonymous cookie sessions: every visitor gets a private table, no signup.
- Images are OCR'd in memory and never stored — only the extracted text is.
- Endpoints are plain `def` (not async) so FastAPI runs them in its
  threadpool; Tesseract is CPU-bound and would block an async event loop.
- A small in-memory rate limiter caps uploads per IP; this app runs behind
  nginx, which passes the real client IP in X-Real-IP.
"""
import csv
import io
import re
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError

from . import db, ocr

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
UPLOADS_PER_WINDOW = 12
WINDOW_SECONDS = 300
SESSION_COOKIE = "rt_session"

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

app = FastAPI(title="Receipt → Spreadsheet", docs_url=None, redoc_url=None)
db.init()

_rate: dict[str, deque] = defaultdict(deque)


def _check_rate_limit(request: Request) -> None:
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "?")
    window = _rate[ip]
    now = time.time()
    while window and now - window[0] > WINDOW_SECONDS:
        window.popleft()
    if len(window) >= UPLOADS_PER_WINDOW:
        raise HTTPException(429, "Too many uploads — try again in a few minutes.")
    window.append(now)


def _session_id(request: Request, response: Response) -> str:
    sid = request.cookies.get(SESSION_COOKIE, "")
    if not re.fullmatch(r"[0-9a-f]{32}", sid):
        sid = uuid.uuid4().hex
        response.set_cookie(
            SESSION_COOKIE, sid,
            max_age=60 * 60 * 24 * db.RETENTION_DAYS,
            httponly=True, samesite="lax", secure=True,
        )
    return sid


def _validate_row(vendor: str, date: str, total, category: str) -> tuple[str, str, float | None, str]:
    vendor = (vendor or "").strip()[:80]
    date = (date or "").strip()
    if date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise HTTPException(422, "Date must be yyyy-mm-dd.")
    if total is not None:
        try:
            total = round(float(total), 2)
        except (TypeError, ValueError):
            raise HTTPException(422, "Total must be a number.")
        if not (0 <= total < 1_000_000):
            raise HTTPException(422, "Total out of range.")
    if category not in ocr.CATEGORIES:
        raise HTTPException(422, "Unknown category.")
    return vendor, date, total, category


@app.post("/api/receipts")
def upload_receipt(request: Request, response: Response, file: UploadFile = File(...)):
    _check_rate_limit(request)
    sid = _session_id(request, response)

    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(415, "Please upload an image (photo or scan of a receipt).")
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Image too large (8 MB max).")

    try:
        fields = ocr.extract_fields(data)
    except UnidentifiedImageError:
        raise HTTPException(415, "That file isn't a readable image.")
    except Image.DecompressionBombError:
        raise HTTPException(413, "Image dimensions too large.")

    db.purge_old()
    row = db.insert(sid, fields["vendor"], fields["date"], fields["total"],
                    fields["category"], fields["raw_text"])
    return row


@app.get("/api/receipts")
def list_receipts(request: Request, response: Response,
                  vendor: str = "", date_from: str = "", date_to: str = ""):
    sid = _session_id(request, response)
    return db.list_rows(sid, vendor.strip(), date_from.strip(), date_to.strip())


@app.patch("/api/receipts/{row_id}")
def edit_receipt(row_id: int, payload: dict, request: Request, response: Response):
    sid = _session_id(request, response)
    vendor, date, total, category = _validate_row(
        payload.get("vendor", ""), payload.get("date", ""),
        payload.get("total"), payload.get("category", "Other"),
    )
    row = db.update(sid, row_id, vendor, date, total, category)
    if row is None:
        raise HTTPException(404, "Receipt not found.")
    return row


@app.get("/api/summary")
def get_summary(request: Request, response: Response):
    sid = _session_id(request, response)
    return db.summary(sid)


@app.get("/api/categories")
def get_categories():
    return ocr.CATEGORIES


@app.delete("/api/receipts/{row_id}")
def delete_receipt(row_id: int, request: Request, response: Response):
    sid = _session_id(request, response)
    if not db.delete(sid, row_id):
        raise HTTPException(404, "Receipt not found.")
    return {"deleted": row_id}


@app.get("/api/export.csv")
def export_csv(request: Request, response: Response,
               vendor: str = "", date_from: str = "", date_to: str = ""):
    sid = _session_id(request, response)
    rows = db.list_rows(sid, vendor.strip(), date_from.strip(), date_to.strip())

    buf = io.StringIO()
    writer = csv.writer(buf)
    def defuse(cell: str) -> str:
        # spreadsheet formula injection: a vendor named "=HYPERLINK(...)"
        # must open as text, not execute — prefix the trigger characters
        return "'" + cell if cell[:1] in ("=", "+", "-", "@", "\t") else cell

    writer.writerow(["date", "vendor", "category", "total"])
    for r in rows:
        writer.writerow([r["date"], defuse(r["vendor"]), r["category"],
                         f'{r["total"]:.2f}' if r["total"] is not None else ""])
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=expenses.csv"},
    )


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/", StaticFiles(directory=STATIC_DIR), name="static")
