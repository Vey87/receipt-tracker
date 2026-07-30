# Receipt → Spreadsheet

Upload a photo of a receipt; get an expense row. The app OCRs the image,
extracts the **vendor, date, total, and category**, and logs it to a running
expense table you can edit inline, filter by vendor/date, and export to CSV —
with a dashboard showing spending by month and by category.

**Live demo:** https://receipts.tonyvt.com — no signup, try it with any
receipt photo. It runs on my own infrastructure (Proxmox → nginx → this app).

## How it works

```
photo upload ──► PIL preprocessing ──► Tesseract OCR ──► field parsing ──► SQLite
                 (rotate, grayscale,                     (regex + scoring
                  upscale, contrast)                      heuristics)
```

- **OCR is fully local** (Tesseract) — no cloud APIs, no per-call cost, and
  nothing leaves the server. Two preprocessed variants (autocontrast and a
  hard black/white threshold) are OCR'd and the better read is kept, because
  real receipt photos have shadows and thermal fade.
- **Field parsing is honest heuristics**, not magic:
  - *Total*: money-shaped numbers are scored — amounts on a `TOTAL`/`AMOUNT DUE`
    line win over bare numbers; `SUBTOTAL`/`TAX` lines are excluded; the largest
    amount is the fallback.
  - *Date*: the formats receipts actually use (`07/28/2026`, `2026-07-28`,
    `Jul 28, 2026`, …) tried in order, normalized to ISO.
  - *Vendor*: the top lines are fuzzy-matched against ~60 known chains, so a
    thermal print that reads as `almart` or `HANNAF0RD` still logs as Walmart
    or Hannaford (substring + `difflib` matching); otherwise the first line
    that looks like a store name is used. Known chains also set the category.
- **When OCR gets it wrong** (it will, on crumpled thermal paper), every field
  is editable inline — including the category — and each row can be expanded
  to show the raw OCR text so you can see exactly what the parser saw.
- **The dashboard is hand-rolled SVG** — stat tiles plus month and category
  bar charts, direct-labeled, with hover tooltips. No chart library.

## Privacy by design

- No accounts. Each browser gets an anonymous session cookie and a private table.
- Uploaded images are processed **in memory and never written to disk**.
- Rows are automatically deleted after 14 days.
- Uploads are rate-limited per IP.

## Stack

FastAPI · SQLite (stdlib `sqlite3`, no ORM) · pytesseract + Pillow · vanilla
JS/HTML/CSS frontend (no framework, no build step).

Choices worth defending: endpoints are sync `def` so FastAPI's threadpool
absorbs the CPU-bound OCR instead of blocking an event loop; the frontend is
~200 lines of plain JS because a table and a dropzone don't need React.

## Run it locally

```bash
sudo apt install tesseract-ocr          # the only system dependency
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/uvicorn app.main:app --reload
# open http://127.0.0.1:8000
```

## Deploy (how the live instance runs)

The demo runs in an LXC container behind nginx with TLS from Let's Encrypt,
managed by PM2:

```bash
pm2 start "./venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8100" \
    --name receipt-tracker --cwd /path/to/receipt-tracker
```

nginx proxies `receipts.tonyvt.com` → port 8100 and passes `X-Real-IP` so the
rate limiter sees real client addresses.

---

Built by [Tony Greenwood](https://tonyvt.com) — part of a series of small,
live, useful tools. MIT licensed.
