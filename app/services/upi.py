from __future__ import annotations

from dataclasses import dataclass
import re

_UPI_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}@[a-zA-Z0-9]{2,32}$")

_PSP_HANDLES: dict[str, str] = {
    "okicici": "ICICI Bank (Google Pay)",
    "okaxis": "Axis Bank (Google Pay)",
    "oksbi": "SBI (Google Pay)",
    "okhdfcbank": "HDFC Bank (Google Pay)",
    "ybl": "Yes Bank (PhonePe)",
    "ibl": "ICICI Bank (PhonePe)",
    "axl": "Axis Bank (PhonePe)",
    "paytm": "Paytm Payments Bank",
    "ptsbi": "SBI (Paytm)",
    "pthdfc": "HDFC Bank (Paytm)",
    "ptaxis": "Axis Bank (Paytm)",
    "ptys": "Yes Bank (Paytm)",
    "upi": "BHIM / NPCI",
    "apl": "Amazon Pay (Axis)",
    "rapl": "Amazon Pay (RBL)",
    "fampay": "FamPay",
    "naviaxis": "Navi (Axis Bank)",
    "superyes": "Super.money (Yes Bank)",
    "slice": "Slice UPI",
    "ikwik": "MobiKwik",
    "sbi": "State Bank of India",
    "icici": "ICICI Bank",
    "hdfcbank": "HDFC Bank",
    "axisbank": "Axis Bank",
    "kotak": "Kotak Mahindra Bank",
    "pnb": "Punjab National Bank",
    "barodampay": "Bank of Baroda",
    "cnrb": "Canara Bank",
    "uboi": "Union Bank of India",
    "indus": "IndusInd Bank",
    "federal": "Federal Bank",
    "yesbank": "Yes Bank",
    "idbi": "IDBI Bank",
    "jio": "JioPay",
    "airtel": "Airtel Payments Bank",
    "jupiteraxis": "Jupiter (Axis Bank)",
    "fi": "Fi Money",
    "postbank": "India Post Payments Bank",
}


@dataclass(frozen=True)
class UpiValidationResult:
    valid: bool
    verified: bool
    normalized: str
    psp_name: str | None
    message: str


def normalize_phone_number(raw: str | None) -> str | None:
    if not raw:
        return None
    digits = re.sub(r"[^0-9]", "", raw.strip())
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) < 10 or len(digits) > 15:
        return None
    return digits


def validate_upi_id(raw: str | None) -> UpiValidationResult:
    cleaned = (raw or "").strip().lower()
    if not cleaned:
        return UpiValidationResult(
            valid=False,
            verified=False,
            normalized="",
            psp_name=None,
            message="Please enter a UPI ID (e.g. name@okicici).",
        )
    if not _UPI_PATTERN.fullmatch(cleaned):
        return UpiValidationResult(
            valid=False,
            verified=False,
            normalized=cleaned,
            psp_name=None,
            message="Invalid UPI ID format. Use name@bankhandle (no spaces).",
        )
    handle = cleaned.split("@", 1)[1]
    psp_name = _PSP_HANDLES.get(handle)
    if psp_name:
        return UpiValidationResult(
            valid=True,
            verified=True,
            normalized=cleaned,
            psp_name=psp_name,
            message=f"Verified UPI handle ({psp_name}).",
        )
    return UpiValidationResult(
        valid=True,
        verified=False,
        normalized=cleaned,
        psp_name=f"@{handle}",
        message=f"Valid UPI ID format (@{handle}). Confirm handle with recipient before paying.",
    )
