"""Receipt OCR and field extraction.

Pipeline: PIL preprocessing -> Tesseract OCR -> regex/heuristic parsing.
Everything is local — no cloud APIs, no cost per call, and uploaded images
are never written to disk (they're OCR'd from memory and discarded).

Parsing a receipt is heuristics, not magic: totals are found by scoring
money-shaped numbers (keyword lines beat bare numbers), dates by trying
the formats receipts actually use, and the vendor by taking the first
plausible line of text. The UI lets the user correct anything we get wrong.
"""
import io
import re
from datetime import datetime

import pytesseract
from PIL import Image, ImageOps

# Lines that are never the vendor name
_VENDOR_NOISE = re.compile(
    r"receipt|invoice|welcome|thank|order|customer|copy|survey|www\.|http|tel[:.]|phone",
    re.IGNORECASE,
)

# 12.34 / 1,234.56 — optionally preceded by $ (no digit directly before/after)
_MONEY = re.compile(r"(?<![\d.])\$?\s?(\d{1,3}(?:,\d{3})*\.\d{2})(?!\d)")

# Keywords that mark the line holding the final amount, and ones that don't
_TOTAL_HINT = re.compile(r"\b(grand\s*total|amount\s*due|balance\s*due|total)\b", re.IGNORECASE)
_TOTAL_ANTIHINT = re.compile(r"\b(sub\s*-?total|tax|tip|change|cash|tender|save[d]?)\b", re.IGNORECASE)

_DATE_PATTERNS = [
    # (regex, strptime formats to try on the match)
    (re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"), ["%Y-%m-%d"]),
    (re.compile(r"\b(\d{1,2}/\d{1,2}/\d{4})\b"), ["%m/%d/%Y", "%d/%m/%Y"]),
    (re.compile(r"\b(\d{1,2}/\d{1,2}/\d{2})\b"), ["%m/%d/%y", "%d/%m/%y"]),
    (re.compile(r"\b(\d{1,2}-\d{1,2}-\d{4})\b"), ["%m-%d-%Y"]),
    (re.compile(r"\b([A-Za-z]{3,9}\.? \d{1,2},? \d{4})\b"), ["%b %d, %Y", "%B %d, %Y", "%b %d %Y", "%B %d %Y"]),
    (re.compile(r"\b(\d{1,2} [A-Za-z]{3,9},? \d{4})\b"), ["%d %b %Y", "%d %B %Y", "%d %b, %Y"]),
]


def image_to_text(data: bytes) -> str:
    """OCR an image held in memory. Raises PIL/UnidentifiedImageError on junk."""
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)          # respect phone-camera rotation
    img = img.convert("L")                      # grayscale
    if img.width < 1000:                        # small photos OCR poorly; upscale
        ratio = 1000 / img.width
        img = img.resize((1000, int(img.height * ratio)))
    img = ImageOps.autocontrast(img)
    # psm 6: "assume a single uniform block of text" — right for receipts
    return pytesseract.image_to_string(img, config="--psm 6")


def parse_total(text: str) -> float | None:
    """Best-guess final amount. Keyword lines win; largest amount is fallback."""
    keyword_hits: list[float] = []
    all_amounts: list[float] = []
    for line in text.splitlines():
        amounts = [float(m.replace(",", "")) for m in _MONEY.findall(line)]
        if not amounts:
            continue
        all_amounts.extend(amounts)
        if _TOTAL_HINT.search(line) and not _TOTAL_ANTIHINT.search(line):
            # a "TOTAL" line usually puts the amount last
            keyword_hits.append(amounts[-1])
    if keyword_hits:
        # several TOTAL-ish lines? the grand total is the largest of them
        return max(keyword_hits)
    if all_amounts:
        return max(all_amounts)
    return None


def parse_date(text: str) -> str:
    """First recognizable date, normalized to ISO yyyy-mm-dd ('' if none)."""
    for pattern, formats in _DATE_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        raw = match.group(1)
        for fmt in formats:
            try:
                return datetime.strptime(raw, fmt).date().isoformat()
            except ValueError:
                continue
    return ""


def parse_vendor(text: str) -> str:
    """First line that looks like a store name rather than boilerplate."""
    for line in text.splitlines()[:8]:
        candidate = line.strip(" *=-_|")
        letters = sum(c.isalpha() for c in candidate)
        if letters < 3 or _VENDOR_NOISE.search(candidate) or _MONEY.search(candidate):
            continue
        return candidate[:80]
    return ""


def extract_fields(data: bytes) -> dict:
    text = image_to_text(data)
    return {
        "vendor": parse_vendor(text),
        "date": parse_date(text),
        "total": parse_total(text),
        "raw_text": text.strip(),
    }
