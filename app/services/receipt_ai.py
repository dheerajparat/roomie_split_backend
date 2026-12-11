from __future__ import annotations

import base64
import json
import logging
import mimetypes
import re
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Any

from app.core.config import settings
from app.schemas.ai import ReceiptAnalysis
from app.services.gemini_ai import gemini_enabled, gemini_json, sniff_mime_type

logger = logging.getLogger(__name__)

_MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_CATEGORY_KEYWORDS = {
    "Groceries": (
        "blinkit",
        "zepto",
        "bigbasket",
        "instamart",
        "dmart",
        "d-mart",
        "grocery",
        "groceries",
        "supermarket",
        "kirana",
        "milk",
        "doodh",
        "curd",
        "dahi",
        "bread",
        "atta",
        "rice",
        "chawal",
        "paneer",
        "eggs",
        "ande",
        "ration",
    ),
    "Vegetables": (
        "vegetable",
        "vegetables",
        "sabzi",
        "sabji",
        "fruits",
        "fal",
        "tomato",
        "tamatar",
        "onion",
        "pyaz",
        "potato",
        "aloo",
        "greens",
        "coriander",
        "dhaniya",
        "fresh produce",
    ),
    "Food & Dining": (
        "swiggy",
        "zomato",
        "restaurant",
        "cafe",
        "pizza",
        "dominos",
        "biryani",
        "burger",
        "mcdonald",
        "kfc",
        "starbucks",
        "dining",
        "dhaba",
        "food",
        "khana",
        "lunch",
        "dinner",
        "breakfast",
        "nashta",
        "tiffin",
    ),
    "Utilities": (
        "electricity",
        "bijli",
        "power bill",
        "bescom",
        "tata power",
        "water bill",
        "pani",
        "wifi",
        "broadband",
        "fiber",
        "fibernet",
        "airtel",
        "jio",
        "vodafone",
        "internet",
        "gas bill",
        "cylinder",
        "indane",
        "recharge",
        "utility",
    ),
    "Rent": (
        "house rent",
        "flat rent",
        "monthly rent",
        "rent receipt",
        "maintenance",
        "society",
        "landlord",
        "kiraya",
        "room rent",
        "rent",
    ),
    "Household": (
        "detergent",
        "surf",
        "vim",
        "harpic",
        "phenyl",
        "cleaner",
        "cleaning",
        "safai",
        "maid",
        "broom",
        "mop",
        "household",
        "plumbing",
        "electrician",
        "hardware",
    ),
    "Snacks": (
        "snack",
        "snacks",
        "chips",
        "lays",
        "biscuit",
        "chocolate",
        "ice cream",
        "cold drink",
        "bakery",
        "cake",
        "coffee",
        "chai",
        "tea",
        "samosa",
        "momo",
        "maggi",
    ),
}

_STRONG_TOTALS = re.compile(
    r"grand\s*total|total\s*amount|net\s*payable|amount\s*paid|"
    r"bill\s*total|total\s*payable|to\s*pay|you\s*paid|"
    r"amount\s*debited|debited\s*amount|paid\s*amount|payment\s*of|"
    r"invoice\s*total|final\s*amount|total\s*due",
    re.IGNORECASE,
)
_IGNORE_TOTALS = re.compile(
    r"sub\s*-?\s*total|subtotal|total\s*items|total\s*qty|"
    r"total\s*quantity|total\s*savings|total\s*discount|taxable|gstin|"
    r"available\s*balance|avl\.?\s*bal|cashback|reward",
    re.IGNORECASE,
)
_UPI_CONTEXT = re.compile(
    r"(?:\b(?:paid\s+to|payment\s+to|sent\s+to|transferred\s+to|"
    r"payment\s+successful|paid\s+successfully|transaction\s+successful|"
    r"money\s+sent|sent\s+successfully|payment\s+completed|payment\s+done|"
    r"debited\s+from|debited|banking\s+name|upi\s+transaction\s+id|"
    r"upi\s+ref|upi\s+id|utr|pay\s+again|gpay|g\s*pay|google\s*pay|"
    r"phonepe|paytm|bhim|cred|amazon\s*pay|fampay|whatsapp\s*pay)\b|"
    r"@(?:ok[a-z]+|ybl|ibl|axl|paytm|ptsbi|pthdfc|ptaxis|ptys|"
    r"sbi|icici|hdfcbank|upi|axisbank|kotak)\b)",
    re.IGNORECASE,
)
_METADATA_OR_BANK = re.compile(
    r"(?:\b(?:utr|ref(?:\s*no)?|txn\s*id|transaction\s*id|order\s*id|"
    r"upi\s*(?:id|ref|transaction\s*id)|a/c|account|avl\.?\s*bal|"
    r"available\s*bal(?:ance)?|balance|cashback|reward|gstin|"
    r"state\s+bank|hdfc\s+bank|icici\s+bank|axis\s+bank|kotak|"
    r"punjab\s+national|bank\s+of|canara\s+bank|union\s+bank|"
    r"yes\s+bank|indusind|idfc)\b|xxxx|\+91|"
    r"\d{1,2}:\d{2}\s*(?:am|pm)?\b|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})",
    re.IGNORECASE,
)
_CURRENCY_AMOUNT = re.compile(
    r"(?:₹|rs\.?|inr)\s*([0-9]{1,3}(?:,[0-9]{2,3})+(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)",
    re.IGNORECASE,
)
_PLAIN_AMOUNT = re.compile(
    r"([0-9]{1,3}(?:,[0-9]{2,3})+(?:\.[0-9]{1,2})?|[0-9]+\.[0-9]{1,2}|[0-9]{1,6})"
)


def analyze_receipt_content(
    *,
    file_bytes: bytes = b"",
    filename: str | None = None,
    content_type: str | None = None,
    supplied_text: str | None = None,
) -> ReceiptAnalysis:
    """Analyze receipt content without requiring a paid AI provider.

    The order is intentionally resilient: extract selectable PDF text/OCR,
    optionally ask a local Ollama vision model for structured JSON, and fill
    any missing fields using deterministic receipt rules.
    """

    text = (supplied_text or "").strip()
    extraction_provider = "text"
    sniffed = sniff_mime_type(file_bytes, content_type)
    is_pdf = (
        sniffed == "application/pdf"
        or (content_type or "").lower() == "application/pdf"
        or (filename or "").lower().endswith(".pdf")
    )
    is_image = (
        (sniffed or "").startswith("image/")
        or (content_type or "").lower().startswith("image/")
        or (filename or "").lower().endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))
    )

    if not text and file_bytes and is_pdf:
        text = _extract_pdf_text(file_bytes)
        extraction_provider = "pdf"
    if not text and file_bytes and is_image and settings.OCR_ENABLED:
        text = _extract_image_text(file_bytes)
        extraction_provider = "ocr" if text else "image"

    rules = _rules_analysis(text, filename=filename)
    provider = "rules" if text else "rules-no-text"
    if extraction_provider in {"pdf", "ocr"} and text:
        provider = f"rules+{extraction_provider}"

    ai_result = None
    ai_provider = settings.AI_PROVIDER.strip().lower()
    if ai_provider not in {"rules", "off", "disabled"}:
        if gemini_enabled() and ai_provider != "ollama":
            ai_result = _gemini_analysis(
                file_bytes=file_bytes,
                filename=filename,
                content_type=sniffed or content_type,
                extracted_text=text,
            )
        if ai_result is None and ai_provider in {"auto", "ollama"}:
            ai_result = _ollama_analysis(
                file_bytes=file_bytes,
                filename=filename,
                content_type=sniffed or content_type,
                extracted_text=text,
            )
    if ai_result:
        provider = "gemini" if gemini_enabled() and ai_provider != "ollama" else "ollama"
        return _merge_ai_and_rules(ai_result, rules, raw_text=text, provider=provider)

    return rules.model_copy(update={"provider": provider})


def _extract_pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(data), strict=False)
        pages = []
        for page in reader.pages[:20]:
            pages.append(page.extract_text() or "")
        extracted = "\n".join(pages).strip()
        if len(extracted) >= 20 or not settings.OCR_ENABLED:
            return extracted

        # Scanned PDF fallback: try OCR on embedded raster images
        ocr_chunks: list[str] = []
        for page in reader.pages[:4]:
            try:
                images = getattr(page, "images", None) or []
            except Exception:
                images = []
            for img in images[:4]:
                img_bytes = getattr(img, "data", b"") or b""
                if img_bytes:
                    ocr_text = _extract_image_text(img_bytes)
                    if ocr_text:
                        ocr_chunks.append(ocr_text)
        return "\n".join(ocr_chunks).strip() or extracted
    except Exception as exc:  # pragma: no cover - depends on malformed PDFs
        logger.debug("PDF text extraction failed: %s", exc)
        return ""


def _extract_image_text(data: bytes) -> str:
    try:
        from PIL import Image, ImageOps
        import pytesseract

        image = ImageOps.exif_transpose(Image.open(BytesIO(data)))
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        return pytesseract.image_to_string(image).strip()
    except Exception as exc:  # OCR binary is optional on cloud deployments.
        logger.debug("Optional image OCR unavailable: %s", exc)
        return ""


def _rules_analysis(text: str, *, filename: str | None) -> ReceiptAnalysis:
    normalized = re.sub(r"\r\n?", "\n", text or "").strip()
    lines = [line.strip() for line in normalized.split("\n") if line.strip()]
    amount = _extract_amount(lines, normalized)
    expense_date = _extract_date(normalized)
    category = _classify_category(normalized)
    title = _extract_title(lines, filename)
    items = _extract_items(lines, title)
    description = _make_description(lines, title, items)
    detected = sum(value is not None for value in (title, amount, category, expense_date))
    warning = None
    if not normalized:
        warning = "No readable text found. Install Ollama for image/PDF vision or fill the fields manually."
    elif detected < 4:
        warning = "Some receipt fields were not detected. Please verify the highlighted values."
    return ReceiptAnalysis(
        title=title,
        amount=amount,
        category=category,
        expense_date=expense_date,
        description=description,
        raw_text=normalized,
        detected_items=items,
        confidence=round(detected / 4, 2),
        provider="rules",
        warning=warning,
    )


def _is_non_amount_number(value: float, raw_token: str) -> bool:
    digits_only = re.sub(r"[^0-9]", "", raw_token)
    if len(digits_only) >= 7:
        return True
    if 2018 <= value <= 2035 and "." not in raw_token:
        return True
    return False


def _extract_amount(lines: list[str], full_text: str) -> float | None:
    def valid(raw: str) -> float | None:
        try:
            value = float(raw.replace(",", "").strip())
        except ValueError:
            return None
        return value if 0 < value <= 500000 else None

    for index, line in enumerate(lines):
        if not _STRONG_TOTALS.search(line) or _IGNORE_TOTALS.search(line):
            continue
        combined = f"{line} {lines[index + 1] if index + 1 < len(lines) else ''}"
        matches = list(_CURRENCY_AMOUNT.finditer(combined))
        if matches:
            value = valid(matches[-1].group(1))
            if value is not None:
                return value
        if not _METADATA_OR_BANK.search(line):
            matches = list(_PLAIN_AMOUNT.finditer(line))
            if matches:
                raw_token = matches[-1].group(1)
                value = valid(raw_token)
                if value is not None and not _is_non_amount_number(value, raw_token):
                    return value

    for line in reversed(lines):
        if not re.search(r"\btotal\b", line, re.IGNORECASE) or _IGNORE_TOTALS.search(line):
            continue
        matches = list(_CURRENCY_AMOUNT.finditer(line))
        if matches:
            value = valid(matches[-1].group(1))
            if value is not None:
                return value
        if not _METADATA_OR_BANK.search(line):
            matches = list(_PLAIN_AMOUNT.finditer(line))
            if matches:
                raw_token = matches[-1].group(1)
                value = valid(raw_token)
                if value is not None and not _is_non_amount_number(value, raw_token):
                    return value

    # Command-style chat often puts the amount after the item name:
    # "add Blinkit 450 paid by me" / "record groceries ₹300".
    command_amount = re.search(
        r"\b(?:add|record|save|log)\b.*?(?:₹|rs\.?|inr)?\s*"
        r"([0-9]{1,3}(?:,[0-9]{2,3})+(?:\.\d{1,2})?|[0-9]+(?:\.\d{1,2})?)\b",
        full_text,
        re.IGNORECASE,
    )
    if command_amount:
        raw_token = command_amount.group(1)
        value = valid(raw_token)
        if value is not None and not _is_non_amount_number(value, raw_token):
            return value

    # Conversational text often has a plain number without a currency symbol:
    # "I paid 450 to Blinkit" / "spent 300 on vegetables" / "600 ka khana".
    if not _UPI_CONTEXT.search(full_text) or len(lines) <= 2:
        conversational_amount = re.search(
            r"\b(?:paid|pay|spent|spend|cost|amount|for)\s*(?:is|of|was)?\s*"
            r"(?:₹|rs\.?|inr)?\s*([0-9]{1,3}(?:,[0-9]{2,3})+(?:\.\d{1,2})?|[0-9]+(?:\.\d{1,2})?)\b",
            full_text,
            re.IGNORECASE,
        )
        if conversational_amount:
            raw_token = conversational_amount.group(1)
            value = valid(raw_token)
            if value is not None and not _is_non_amount_number(value, raw_token):
                return value
        hinglish_amount = re.search(
            r"\b([0-9]{1,3}(?:,[0-9]{2,3})+(?:\.\d{1,2})?|[0-9]+(?:\.\d{1,2})?)\s*"
            r"(?:rs\.?|inr|rupees?|rupaye|rupaiye|ka|ki|ke|wala|wali)\b",
            full_text,
            re.IGNORECASE,
        )
        if hinglish_amount:
            raw_token = hinglish_amount.group(1)
            value = valid(raw_token)
            if value is not None and not _is_non_amount_number(value, raw_token):
                return value

    values = []
    for line in lines:
        if _IGNORE_TOTALS.search(line):
            continue
        for match in _CURRENCY_AMOUNT.finditer(line):
            val = valid(match.group(1))
            if val is not None:
                values.append(val)
    if values:
        return max(values)

    # UPI screenshot fallback when OCR drops or garbles the ₹ glyph.
    if _UPI_CONTEXT.search(full_text):
        standalone = re.compile(
            r"^(?:₹|\?|f|r|t|र|rs\.?|inr)?\s*"
            r"([0-9]{1,3}(?:,[0-9]{2,3})*(?:\.[0-9]{1,2})?|[0-9]{1,6}(?:\.[0-9]{1,2})?)\s*(?:/-)?$",
            re.IGNORECASE,
        )
        for line in lines[:20]:
            if not _METADATA_OR_BANK.search(line):
                phrase = re.search(
                    r"\b(?:payment\s+of|you\s+paid|paid|sent|debited|amount)\s*(?:is|of)?\s*"
                    r"(?:₹|\?|f|r|rs\.?|inr)?\s*([0-9]{1,3}(?:,[0-9]{2,3})*(?:\.[0-9]{1,2})?|[0-9]{1,6}(?:\.[0-9]{1,2})?)\b",
                    line,
                    re.IGNORECASE,
                )
                if phrase:
                    raw_token = phrase.group(1)
                    val = valid(raw_token)
                    if val is not None and not _is_non_amount_number(val, raw_token):
                        return val
            parts = re.split(r"\s{2,}", line.strip())
            if len(parts) >= 2:
                col_match = standalone.match(parts[-1].strip())
                if col_match:
                    raw_token = col_match.group(1)
                    val = valid(raw_token)
                    if val is not None and not _is_non_amount_number(val, raw_token):
                        return val
            if _METADATA_OR_BANK.search(line) or ":" in line or "@" in line or "%" in line:
                continue
            m = standalone.match(line.strip())
            if m:
                raw_token = m.group(1)
                val = valid(raw_token)
                if val is not None and not _is_non_amount_number(val, raw_token):
                    return val

    # Short expense messages without currency symbol:
    # "Blinkit 450", "sabzi 120 today", "450 ka blinkit", "doodh 60"
    if len(lines) <= 2 and len(full_text) <= 120:
        trailing = re.search(
            r"(?:^|\s)([0-9]{1,6}(?:\.[0-9]{1,2})?)\s*(?:rs\.?|inr|rupees?|rupaye|ka|ki|ke)?(?:\s+(?:today|yesterday|aaj|kal|paid|by|split)\b.*)?$",
            full_text.strip(),
            re.IGNORECASE,
        )
        if trailing:
            value = valid(trailing.group(1))
            if value is not None:
                return value
        leading = re.match(
            r"^\s*(?:₹|rs\.?|inr)?\s*([0-9]{1,6}(?:\.[0-9]{1,2})?)\s*(?:rs\.?|inr|rupees?|rupaye)?\s+(?:ka|ki|ke|for|to|on)\s+",
            full_text.strip(),
            re.IGNORECASE,
        )
        if leading:
            value = valid(leading.group(1))
            if value is not None:
                return value

    return None


def _extract_date(text: str) -> date | None:
    today = date.today()
    current_year = today.year

    def make(year: int, month: int, day: int) -> date | None:
        if not 2018 <= year <= current_year + 1:
            return None
        try:
            return date(year, month, day)
        except ValueError:
            return None

    match = re.search(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", text)
    if match:
        parsed = make(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if parsed:
            return parsed

    match = re.search(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b", text)
    if match:
        year = int(match.group(3))
        if year < 100:
            year += 2000
        parsed = make(year, int(match.group(2)), int(match.group(1)))
        if parsed:
            return parsed

    for match in re.finditer(
        r"\b(\d{1,2})[ \t-]+([A-Za-z]{3,9})(?:,?[ \t]+|['-])(20\d{2}|\d{2})(?!\s*:)\b",
        text,
    ):
        month = _MONTHS.get(match.group(2).lower())
        year = int(match.group(3))
        if year < 100:
            year += 2000
        if month:
            parsed = make(year, month, int(match.group(1)))
            if parsed:
                return parsed

    for match in re.finditer(r"\b([A-Za-z]{3,9})[ \t]+(\d{1,2})[, \t]+(20\d{2})\b", text):
        month = _MONTHS.get(match.group(1).lower())
        if month:
            parsed = make(int(match.group(3)), month, int(match.group(2)))
            if parsed:
                return parsed

    for short_pat, day_first in (
        (r"\b(\d{1,2})[ \t]+([A-Za-z]{3,9})\b", True),
        (r"\b([A-Za-z]{3,9})[ \t]+(\d{1,2})\b", False),
    ):
        for match in re.finditer(short_pat, text):
            month_str = match.group(2 if day_first else 1).lower()
            day_str = match.group(1 if day_first else 2)
            month = _MONTHS.get(month_str)
            if month:
                parsed = make(current_year, month, int(day_str))
                if parsed and parsed > today + timedelta(days=7):
                    parsed = make(current_year - 1, month, int(day_str))
                if parsed:
                    return parsed

    if re.search(r"\b(?:parso|day\s+before\s+yesterday)\b|परसों", text, re.IGNORECASE):
        return today - timedelta(days=2)
    if re.search(r"\byesterday\b|कल", text, re.IGNORECASE):
        return today - timedelta(days=1)
    if re.search(r"\b(?:today|aaj|kal\s+nahi)\b|आज", text, re.IGNORECASE):
        return today
    if re.search(r"\bkal\b", text, re.IGNORECASE):
        return today - timedelta(days=1)
    return None


def _classify_category(text: str) -> str | None:
    lower = text.lower()
    scored = [
        (sum(lower.count(keyword) for keyword in keywords), category)
        for category, keywords in _CATEGORY_KEYWORDS.items()
    ]
    score, category = max(scored, default=(0, ""))
    return category if score else None


def _clean_upi_payee(raw: str) -> str:
    cleaned = raw.strip()
    cleaned = re.sub(
        r"\s*(?:₹|rs\.?|inr)\s*[0-9]{1,3}(?:,[0-9]{2,3})*(?:\.[0-9]{1,2})?\s*(?:/-)?$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(
        r"\s{2,}(?:₹|\?|f|r|t|र)?\s*[0-9]{1,3}(?:,[0-9]{2,3})*(?:\.[0-9]{1,2})?\s*(?:/-)?$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\s+(?:at|on)\s+\d.*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+(?:is\s+)?successful\b.*$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip(" :-\t")


def _extract_upi_payee(lines: list[str], noise: re.Pattern[str]) -> str | None:
    def valid_payee(text: str) -> bool:
        lower = text.strip().lower()
        if len(lower) < 2 or len(lower) > 70:
            return False
        if "@" in lower or re.fullmatch(r"[\d\s₹.,:/+()-]+", lower):
            return False
        if re.fullmatch(r"\+?\d[\d\s-]{6,}", lower):
            return False
        return not noise.search(lower) and not _METADATA_OR_BANK.search(lower)

    labeled = re.compile(
        r"^(?:paid\s+to|payment\s+to|sent\s+to|transferred\s+to|pay\s+to|"
        r"banking\s+name|payee\s+name|merchant\s+name|beneficiary|receiver|to)\s*[:\-]\s*(.+)$",
        re.IGNORECASE,
    )
    spaced = re.compile(
        r"^(?:paid\s+to|payment\s+to|sent\s+to|transferred\s+to|pay\s+to)\s+(.+)$",
        re.IGNORECASE,
    )
    header_only = re.compile(
        r"^(?:paid\s+to|payment\s+to|sent\s+to|transferred\s+to|pay\s+to|"
        r"banking\s+name|payee\s+name|merchant\s+name|to)\s*[:\-]?$",
        re.IGNORECASE,
    )

    for idx, line in enumerate(lines):
        m = labeled.match(line) or spaced.match(line)
        if m:
            candidate = _clean_upi_payee(m.group(1))
            if valid_payee(candidate):
                return candidate
        if header_only.match(line):
            for offset in range(1, 4):
                if idx + offset >= len(lines):
                    break
                nxt = lines[idx + offset].strip()
                banking = re.match(
                    r"^(?:banking\s+name|payee\s+name|merchant\s+name)\s*[:\-]\s*(.+)$",
                    nxt,
                    re.IGNORECASE,
                )
                candidate = _clean_upi_payee(banking.group(1) if banking else nxt)
                if valid_payee(candidate):
                    return candidate

    for line in lines:
        banking = re.match(
            r"^(?:banking\s+name|payee\s+name|merchant\s+name)\s*[:\-]\s*(.+)$",
            line,
            re.IGNORECASE,
        )
        if banking:
            candidate = _clean_upi_payee(banking.group(1))
            if valid_payee(candidate):
                return candidate
    return None


def _extract_title(lines: list[str], filename: str | None) -> str | None:
    noise = re.compile(
        r"invoice|tax|receipt|order\s*id|invoice\s*no|date|total|amount|"
        r"payment\s+(?:successful|completed|done|failed|details)|"
        r"transaction\s+(?:successful|completed|details|id)|"
        r"paid\s+successfully|money\s+sent|sent\s+successfully|"
        r"transfer\s+details|paid\s+to|payment\s+to|sent\s+to|transferred\s+to|"
        r"debited\s+from|banking\s+name|pay\s+again|split\s+expense|"
        r"phonepe|google\s*pay|g\s*pay|gpay|paytm|bhim|cred|amazon\s*pay|"
        r"completed|successful|upi|gstin|phone|address|www\.|https?://|"
        r"^(?:name|item|description|particulars|qty|quantity|rate|price|unit|remarks?|from)$",
        re.IGNORECASE,
    )

    upi_payee = _extract_upi_payee(lines, noise)
    if upi_payee:
        return upi_payee

    # Conversational inputs often arrive as one or two lines.  Do not match
    # conversational rules across multi-line receipt/UPI OCR dumps.
    if len(lines) <= 2:
        conversational = " ".join(lines)
        # Strip trailing split / exclusion / payer / command clauses before extracting item name.
        stripped_conv = re.sub(
            r"\b(?:sabke\s+liye|sab\s+ke\s+liye|except\s+.*|excluding\s+.*|exclude\s+.*|"
            r"(?:and\s+)?(?:not\s+includ(?:e|ing)|don'?t\s+include|do\s+not\s+include)\s+.*|"
            r"without\s+.*|split\s+(?:with|between|among)\s+.*|share\s+with\s+.*|"
            r"ko\s+\d+\s*(?:logon|log|people|roommates|members).*|"
            r"(?:bas|sirf|only|just)\s+.*?(?:ke\s+liye|chhor\s*ke|chhod\s*ke|chhodkar|ke\s+bina|ke\s+alawa).*|"
            r"paid\s+by\s+.*|maine\s+(?:diya|pay\s+kiya|bhar\s+diya).*)\s*$",
            "",
            conversational,
            flags=re.IGNORECASE,
        ).strip()
        conv_source = stripped_conv or conversational
        patterns = (
            r"\b(?:add|record|save|log)\s+(?!karo\b)(.+?)(?=\s+(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?\b|\s+(?:paid|by|split|for|today|aaj|on|karo|kar\s*do)\b|$)",
            r"\b(?:paid|pay|spent|sent|debited)\s+(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?\s+(?:to|at|for|on)\s+(.+?)(?=\s+(?:today|yesterday|aaj|kal|parso|on|dated|split|for|maine|tha|hai|karo)\b|$)",
            r"\b(?:bought|buy|ordered)\s+(.+?)(?=\s+(?:for|at|from|on|today|yesterday|aaj|kal|parso)\b|\s+(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?\b|$)",
            r"(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?\s*(?:rs\.?|inr|rupees?|rupaye|rupaiye)?\s*(?:ka|ki|ke|for|to)\s+([A-Za-z\u0900-\u097F][A-Za-z0-9\u0900-\u097F &'.-]{1,45}?)(?=\s+(?:expense|mangwaya|order\s*kiya|laya|liya|kharida|bhar\s*diya|pay\s*kiya|diya|kiya|add\s+karo|record\s+karo|save\s+karo|karo|jodo|today|yesterday|aaj|kal|parso|tha|thi|hai|hoon|hu|paid|by|split|ko)\b|$)",
            r"(?:(?:₹|rs\.?|inr)\s*[\d,]+(?:\.\d+)?|[\d,]+(?:\.\d+)?\s*(?:rs\.?|inr|rupees?|rupaye|rupaiye))\s+([A-Za-z\u0900-\u097F][A-Za-z0-9\u0900-\u097F &'.-]{1,45}?)(?=\s+(?:expense|mangwaya|order\s*kiya|laya|liya|kharida|bhar\s*diya|pay\s*kiya|diya|kiya|add\s+karo|record\s+karo|save\s+karo|karo|jodo|today|yesterday|aaj|kal|parso|tha|thi|hai|hoon|hu|paid|by|split|ko)\b|$)",
            r"\b(?:for|on)\s+(.+?)(?=\s+(?:today|yesterday|aaj|kal|parso|on)\b|\s+(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?\b|$)",
            r"^\s*(?:bhai|yaar|dosto|aaj|kal|parso|subah|raat|sham|maine|humne|mere|mera|meri|\s)*([A-Za-z\u0900-\u097F][A-Za-z0-9\u0900-\u097F &'.-]{1,45}?)\s+(?:laya|liya|mangwaya|kharida|ka|ki|ke|for)?\s*(?:₹|rs\.?|inr)?\s*[\d,]+(?:\.\d+)?\b",
        )
        stop_words = {"karo", "mere", "mera", "meri", "aaj", "kal", "parso", "expense", "bill", "record", "add", "save", "split"}
        for pattern in patterns:
            match = re.search(pattern, conv_source, re.IGNORECASE)
            if match:
                candidate = re.sub(r"[^\w&' .-]", " ", match.group(1), flags=re.UNICODE)
                candidate = re.sub(
                    r"^(?:bhai|yaar|dosto|aaj|kal|parso|subah|raat|sham|maine|humne|mere|mera|meri|se)\s+",
                    "",
                    candidate,
                    flags=re.IGNORECASE,
                )
                candidate = re.sub(
                    r"\s+(?:expense|mangwaya|order\s*kiya|laya|liya|kharida|bhar\s*diya|pay\s*kiya|diya|kiya|add\s+karo|record\s+karo|save\s+karo|karo|tha|thi|hai|hoon|hu)$",
                    "",
                    candidate,
                    flags=re.IGNORECASE,
                )
                candidate = re.sub(r"\s+", " ", candidate).strip(" .,-")
                if (
                    2 <= len(candidate) <= 70
                    and candidate.lower() not in stop_words
                    and not re.fullmatch(r"[\d .,/-]+", candidate)
                    and not noise.search(candidate)
                ):
                    return candidate.title() if candidate.islower() else candidate

    for line in lines:
        cleaned = _clean_upi_payee(line)
        cleaned = re.sub(r"[^\w&' .-]", " ", cleaned, flags=re.UNICODE).strip()
        if 2 <= len(cleaned) <= 70 and not noise.search(cleaned) and not _METADATA_OR_BANK.search(cleaned):
            if not re.fullmatch(r"[\d .,/-]+", cleaned) and not re.match(r"^\d{1,2}\s+[A-Za-z]{3,9}\b", cleaned):
                return cleaned
    if filename:
        base = re.sub(r"\.[^.]+$", "", filename)
        base = re.sub(r"[_-]+", " ", base).strip()
        if re.match(
            r"^(?:screenshot|screen\s*shot|img|pxl|dsc|whatsapp\s*image|wa\d*|shared|doc|scan|pdf|scaled|image\s*picker)\b",
            base,
            re.I,
        ):
            base = re.sub(
                r"^(?:screenshot|screen\s*shot|img|pxl|dsc|whatsapp\s*image|wa|shared|doc|scan|pdf|scaled|image\s*picker)\b",
                "",
                base,
                flags=re.I,
            )
            base = re.sub(r"\b(?:google\s*pay|gpay|phonepe|paytm|bhim|upi|amazon)\b", " ", base, flags=re.I)
            base = re.sub(r"\b\d{4,}\b", " ", base)
        base = re.sub(r"\s+", " ", base).strip()
        if len(base) >= 3 and not re.fullmatch(r"[\d\s]+", base):
            return base
    return None


def _extract_items(lines: list[str], title: str | None) -> list[str]:
    items = []
    for line in lines:
        if line == title or len(line) < 3 or len(line) > 80:
            continue
        if re.search(r"total|subtotal|invoice|tax|date|order\s*id|gstin", line, re.I):
            continue
        if re.fullmatch(r"[\d ₹$,.:/-]+", line):
            continue
        if line not in items:
            items.append(line)
        if len(items) == 6:
            break
    return items


def _make_description(lines: list[str], title: str | None, items: list[str]) -> str | None:
    if not lines:
        return None
    chosen = items[:4] or [line for line in lines if line != title][:4]
    if not chosen:
        return None
    return " | ".join(chosen)[:500]


def _gemini_analysis(
    *,
    file_bytes: bytes,
    filename: str | None,
    content_type: str | None,
    extracted_text: str,
) -> dict[str, Any] | None:
    prompt = (
        "You are RoomieSplit's multilingual expense parser. Read the user text, "
        "receipt image, or PDF and return ONLY JSON with these keys: "
        "title, amount, category, expense_date, description, detected_items, "
        "language, paid_by_name, split_with_names. "
        "Understand Hindi, Hinglish, English, Marathi, Gujarati, Bengali, Tamil, "
        "Telugu and other languages. Keep title/description natural to the input "
        "language, but normalize category to exactly one of Groceries, Vegetables, "
        "Food & Dining, Utilities, Rent, Household, Snacks, Other. "
        "TITLE RULE: title must be only a short merchant, shop, bill, or item name "
        "(for example Blinkit, Electricity bill, Vegetables). Never put the whole "
        "user sentence or receipt text into title. For 'I paid 450 to Blinkit today' "
        "return title='Blinkit', amount=450. For UPI payment screenshots (Google Pay, "
        "PhonePe, Paytm, BHIM, Amazon Pay, CRED), extract the payee/recipient/merchant "
        "name as title (never 'Paid to', 'Payment Successful', 'Transaction Successful', "
        "or the UPI app name), the paid amount as amount, the transaction date as "
        "expense_date, and put UTR/UPI Ref in description. Extract payer and split names "
        "only when the input clearly says them; otherwise use null or []. "
        "Use ISO date YYYY-MM-DD or null; amount is a number or null; never guess "
        "missing values.\n\n"
        f"Filename: {filename or 'unknown'}\n"
        f"OCR/text found locally:\n{extracted_text[:12000]}"
    )
    resolved_mime = sniff_mime_type(file_bytes, content_type)
    if not resolved_mime:
        resolved_mime = mimetypes.guess_type(filename or "")[0]
    return gemini_json(
        prompt,
        file_bytes=file_bytes,
        mime_type=resolved_mime if file_bytes else None,
    )


def _ollama_analysis(
    *,
    file_bytes: bytes,
    filename: str | None,
    content_type: str | None,
    extracted_text: str,
) -> dict[str, Any] | None:
    prompt = (
        "Extract expense data from this receipt or bill. Return ONLY valid JSON "
        "with keys title, amount, category, expense_date, description, detected_items. "
        "Use ISO date YYYY-MM-DD or null. amount must be a number or null. "
        "category must be one of Groceries, Vegetables, Food & Dining, Utilities, "
        "Rent, Household, Snacks, Other. Never invent missing values.\n\n"
        f"Filename: {filename or 'unknown'}\n"
        f"Extracted text:\n{extracted_text[:12000]}"
    )
    payload: dict[str, Any] = {
        "model": settings.OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0},
    }
    resolved_mime = content_type or mimetypes.guess_type(filename or "")[0] or ""
    if file_bytes and resolved_mime.lower().startswith("image/"):
        payload["images"] = [base64.b64encode(file_bytes).decode("ascii")]

    endpoint = f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/generate"
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=max(1, settings.OLLAMA_TIMEOUT_SECONDS)
        ) as response:
            body = json.loads(response.read().decode("utf-8"))
        raw = body.get("response", "")
        if isinstance(raw, dict):
            return raw
        if not isinstance(raw, str):
            return None
        raw = raw.strip().removeprefix("```json").removesuffix("```").strip()
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            return None
        parsed = json.loads(raw[start : end + 1])
        return parsed if isinstance(parsed, dict) else None
    except (OSError, urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        logger.debug("Local Ollama unavailable: %s", exc)
        return None


def _merge_ai_and_rules(
    ai: dict[str, Any],
    rules: ReceiptAnalysis,
    *,
    raw_text: str,
    provider: str,
) -> ReceiptAnalysis:
    amount = _to_amount(ai.get("amount")) or rules.amount
    expense_date = _to_date(ai.get("expense_date") or ai.get("date")) or rules.expense_date
    category = _normalize_category(ai.get("category")) or rules.category
    title = _clean_ai_title(ai.get("title")) or rules.title
    description = _clean_string(ai.get("description")) or rules.description
    raw_items = ai.get("detected_items")
    items = [str(value).strip() for value in raw_items if str(value).strip()] if isinstance(raw_items, list) else rules.detected_items
    detected = sum(value is not None for value in (title, amount, category, expense_date))
    return ReceiptAnalysis(
        title=title,
        amount=amount,
        category=category,
        expense_date=expense_date,
        description=description,
        raw_text=raw_text,
        detected_items=items[:10],
        confidence=round(max(rules.confidence, detected / 4), 2),
        provider=provider,
        warning=None if detected == 4 else "Please verify any fields the local AI could not read.",
        language=_clean_string(ai.get("language") or ai.get("source_language")),
        paid_by_name=_clean_string(ai.get("paid_by_name") or ai.get("paid_by")),
        split_with_names=_clean_string_list(ai.get("split_with_names") or ai.get("split_with")),
    )


def _clean_string(value: Any) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value[:500] if value else None


def _clean_ai_title(value: Any) -> str | None:
    cleaned = _clean_string(value)
    if not cleaned:
        return None
    if re.fullmatch(
        r"(?:name|item|description|particulars|qty|quantity|rate|price|unit|remarks?)",
        cleaned,
        re.IGNORECASE,
    ):
        return None
    # A model occasionally echoes the prompt or the complete message despite
    # the schema.  Keep a useful short label in that case.
    if len(cleaned) <= 80 and not re.search(r"\b(i\s+(paid|spent)|please|add this|amount is)\b", cleaned, re.I):
        return cleaned
    shortened = _extract_title([cleaned], None)
    return shortened or cleaned[:80].strip()


def _clean_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for text in (_clean_string(item) for item in value) if text][:10]


def _to_amount(value: Any) -> float | None:
    if value is None:
        return None
    try:
        parsed = float(str(value).replace(",", "").replace("₹", "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if 0 < parsed <= 500000 else None


def _to_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _normalize_category(value: Any) -> str | None:
    if not value:
        return None
    value = str(value).strip().lower()
    for category in (*_CATEGORY_KEYWORDS.keys(), "Other"):
        if category.lower() == value:
            return category
    return None
