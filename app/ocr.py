"""Receipt OCR and field extraction.

Pipeline: PIL preprocessing -> Tesseract OCR (two variants, best kept) ->
regex/heuristic parsing -> known-vendor correction.

Everything is local — no cloud APIs, no cost per call, and uploaded images
are never written to disk (they're OCR'd from memory and discarded).

Parsing a receipt is heuristics, not magic:
- totals are found by scoring money-shaped numbers (keyword lines beat bare
  numbers, SUBTOTAL/TAX lines are excluded, largest amount is the fallback)
- dates by trying the formats receipts actually use, normalized to ISO
- the vendor by fuzzy-matching the top lines against ~60 known chains
  (thermal prints often drop the first letters — "almart" is Walmart),
  falling back to the first plausible line of text
The UI lets the user correct anything we get wrong.
"""
import difflib
import io
import re
from datetime import datetime

import pytesseract
from PIL import Image, ImageFilter, ImageOps

# Decompression-bomb guard: a small PNG can decode to a gigantic bitmap.
# 40 MP is far beyond any real receipt photo; PIL raises past this.
Image.MAX_IMAGE_PIXELS = 40_000_000

# ---------------------------------------------------------------- categories

CATEGORIES = ["Groceries", "Dining", "Fuel", "Pharmacy", "Hardware", "Retail", "Other"]

# Canonical name -> category for chains we recognize. Keys are matched
# against normalized (lowercase, alphanumeric-only) OCR lines.
KNOWN_VENDORS: dict[str, str] = {
    # groceries
    "Walmart": "Groceries", "Target": "Retail", "Costco": "Groceries",
    "Kroger": "Groceries", "Aldi": "Groceries", "Trader Joe's": "Groceries",
    "Whole Foods": "Groceries", "Hannaford": "Groceries", "Price Chopper": "Groceries",
    "Shaw's": "Groceries", "Market Basket": "Groceries", "Sam's Club": "Groceries",
    "BJ's Wholesale": "Groceries", "Dollar General": "Retail", "Family Dollar": "Retail",
    "Dollar Tree": "Retail",
    # dining
    "McDonald's": "Dining", "Burger King": "Dining", "Wendy's": "Dining",
    "Dunkin": "Dining", "Starbucks": "Dining", "Subway": "Dining",
    "Taco Bell": "Dining", "Pizza Hut": "Dining", "Domino's": "Dining",
    "KFC": "Dining", "Chipotle": "Dining", "Panera Bread": "Dining",
    "Chick-fil-A": "Dining",
    # fuel / convenience
    "Shell": "Fuel", "Exxon": "Fuel", "Mobil": "Fuel", "Sunoco": "Fuel",
    "Citgo": "Fuel", "Irving": "Fuel", "Speedway": "Fuel", "Circle K": "Fuel",
    "Cumberland Farms": "Fuel", "Maplefields": "Fuel", "7-Eleven": "Fuel",
    # pharmacy
    "CVS": "Pharmacy", "Walgreens": "Pharmacy", "Rite Aid": "Pharmacy",
    # hardware / auto
    "Home Depot": "Hardware", "Lowe's": "Hardware", "Ace Hardware": "Hardware",
    "Tractor Supply": "Hardware", "AutoZone": "Hardware", "O'Reilly Auto": "Hardware",
    "Advance Auto Parts": "Hardware", "Harbor Freight": "Hardware",
    # retail
    "Best Buy": "Retail", "Staples": "Retail", "Office Depot": "Retail",
    "PetSmart": "Retail", "Petco": "Retail", "TJ Maxx": "Retail",
    "Marshalls": "Retail", "Kohl's": "Retail", "Old Navy": "Retail",
    "GameStop": "Retail", "Michaels": "Retail", "IKEA": "Retail",
    "Amazon": "Retail",
}

def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())

_VENDOR_KEYS = {_normalize(name): name for name in KNOWN_VENDORS}

# fallback category hints when the vendor isn't a known chain
_CATEGORY_HINTS = [
    (re.compile(r"grocer|market|food\s?store|supermarket", re.I), "Groceries"),
    (re.compile(r"pizza|grill|cafe|coffee|restaurant|diner|deli|bakery|bar\b", re.I), "Dining"),
    (re.compile(r"fuel|gas\b|gasoline|petro", re.I), "Fuel"),
    (re.compile(r"pharmacy|drug\s?store|rx\b", re.I), "Pharmacy"),
    (re.compile(r"hardware|lumber|auto\s?parts|tool", re.I), "Hardware"),
]

# ------------------------------------------------------------------- parsing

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


def _prepare(data: bytes) -> Image.Image:
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img)          # respect phone-camera rotation
    img = img.convert("L")                      # grayscale
    if img.width < 1400:                        # phone photos OCR poorly small
        ratio = 1400 / img.width
        img = img.resize((1400, int(img.height * ratio)), Image.LANCZOS)
    img = img.filter(ImageFilter.MedianFilter(3))   # knock out sensor noise
    return ImageOps.autocontrast(img)


def image_to_text(data: bytes) -> str:
    """OCR an image held in memory. Raises PIL/UnidentifiedImageError on junk.

    Real receipt photos vary (shadows, thermal fade), so we OCR two
    preprocessed variants — plain autocontrast and a hard black/white
    threshold — and keep whichever result reads more like a receipt.
    """
    base = _prepare(data)
    binarized = base.point(lambda p: 255 if p > 150 else 0)

    best_text, best_score = "", -1.0
    for variant in (base, binarized):
        # psm 6: "assume a single uniform block of text" — right for receipts
        text = pytesseract.image_to_string(variant, config="--psm 6")
        # a good read has many letters and money-shaped numbers
        score = sum(c.isalnum() for c in text) + 40 * len(_MONEY.findall(text))
        if score > best_score:
            best_text, best_score = text, score
    return best_text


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


def match_known_vendor(line: str) -> str | None:
    """Match an OCR'd line against known chains, tolerating mangled reads.

    Substring match catches truncation ("almart" ⊂ "walmart" — thermal
    prints often lose the leading edge); difflib catches swapped/dropped
    letters ("wa1mart"). Both require ≥4 chars so "cvs" can't false-match.
    """
    norm = _normalize(line)
    if len(norm) < 3:
        return None
    for key, name in _VENDOR_KEYS.items():
        if norm == key:
            return name
        if len(norm) >= 4 and (norm in key or key in norm):
            return name
    close = difflib.get_close_matches(norm, _VENDOR_KEYS.keys(), n=1, cutoff=0.8)
    if close:
        return _VENDOR_KEYS[close[0]]
    # last chance: fuzzy-match the *start* of the line against each key, so
    # "wa1mart supercenter" (letter swap + extra words) still finds Walmart
    for key, name in _VENDOR_KEYS.items():
        if len(norm) >= len(key) >= 5 and \
                difflib.SequenceMatcher(None, norm[: len(key)], key).ratio() >= 0.8:
            return name
    return None


def parse_vendor(text: str) -> tuple[str, str]:
    """(vendor, category). Known chains win; else first plausible line."""
    lines = text.splitlines()[:8]

    for line in lines:
        known = match_known_vendor(line)
        if known:
            return known, KNOWN_VENDORS[known]

    for line in lines:
        candidate = line.strip(" *=-_|")
        letters = sum(c.isalpha() for c in candidate)
        if letters < 3 or _VENDOR_NOISE.search(candidate) or _MONEY.search(candidate):
            continue
        for hint, category in _CATEGORY_HINTS:
            if hint.search(candidate):
                return candidate[:80], category
        return candidate[:80], "Other"
    return "", "Other"


def extract_fields(data: bytes) -> dict:
    text = image_to_text(data)
    vendor, category = parse_vendor(text)
    return {
        "vendor": vendor,
        "category": category,
        "date": parse_date(text),
        "total": parse_total(text),
        "raw_text": text.strip(),
    }
