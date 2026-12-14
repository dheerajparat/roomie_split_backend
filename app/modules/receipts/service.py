"""Receipt upload validation, duplicate hash detection, and extraction orchestration."""

import hashlib

from fastapi import UploadFile
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.constants import ALLOWED_RECEIPT_MIME_TYPES
from app.core.exceptions import PayloadTooLargeError, ValidationError
from app.modules.expenses.models import Expense
from app.modules.expenses.repository import ExpenseRepository
from app.modules.receipts.schemas import ReceiptAnalysis
from app.services.gemini_ai import sniff_mime_type
from app.services.receipt_ai import analyze_receipt_content
from app.shared.permissions import require_active_room_member

_ALLOWED_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png", ".webp", ".gif")


async def read_upload_bounded(file: UploadFile, max_bytes: int) -> bytes:
    """Read an UploadFile in chunks, aborting immediately if size exceeds max_bytes."""
    chunks: list[bytes] = []
    total = 0
    chunk_size = 64 * 1024
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError(
                f"Receipt files must be smaller than {settings.AI_MAX_UPLOAD_MB} MB."
            )
        chunks.append(chunk)
    return b"".join(chunks)


class ReceiptService:
    """Service wrapper for receipt/PDF parsing with strict upload security validation."""

    @staticmethod
    async def analyze_upload(
        *,
        file: UploadFile | None,
        supplied_text: str | None,
        room_id: int | None = None,
        db: Session | None = None,
        user_id: int | None = None,
    ) -> ReceiptAnalysis:
        if file is None and not (supplied_text or "").strip():
            raise ValidationError("Send a receipt file or receipt text.")

        file_bytes = b""
        filename = file.filename if file else None
        content_type = file.content_type if file else None

        if file is not None:
            file_bytes = await read_upload_bounded(file, settings.max_upload_bytes)
            if file_bytes:
                sniffed = sniff_mime_type(file_bytes, content_type)
                ext_ok = (filename or "").strip().lower().endswith(_ALLOWED_EXTENSIONS)
                if sniffed not in ALLOWED_RECEIPT_MIME_TYPES and not ext_ok:
                    raise ValidationError(
                        "Unsupported file format. Please upload a PDF or image (JPEG, PNG, WEBP, GIF)."
                    )

        digest = hashlib.sha256(file_bytes).hexdigest() if file_bytes else None

        analysis = await run_in_threadpool(
            analyze_receipt_content,
            file_bytes=file_bytes,
            filename=filename,
            content_type=content_type,
            supplied_text=supplied_text,
        )

        dup_detected = False
        dup_expense_id: int | None = None
        if digest and room_id is not None and db is not None and user_id is not None:
            require_active_room_member(db, room_id, user_id)
            att = ExpenseRepository(db).find_attachment_by_hash_in_room(room_id, digest)
            if att is not None:
                dup_detected = True
                dup_expense_id = att.expense_id
            else:
                exp_match = (
                    db.query(Expense)
                    .filter(Expense.room_id == room_id, Expense.receipt_hash == digest)
                    .first()
                )
                if exp_match is not None:
                    dup_detected = True
                    dup_expense_id = exp_match.id

        return analysis.model_copy(
            update={
                "receipt_hash": digest,
                "duplicate_detected": dup_detected,
                "duplicate_expense_id": dup_expense_id,
            }
        )
