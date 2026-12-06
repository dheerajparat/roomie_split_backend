from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool

from app.core.config import settings
from app.models.user import User
from app.routers.deps import get_current_user
from app.schemas.ai import ReceiptAnalysis
from app.services.receipt_ai import analyze_receipt_content

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/receipt/analyze", response_model=ReceiptAnalysis)
async def analyze_receipt(
    file: UploadFile | None = File(default=None),
    text: str | None = Form(default=None),
    current_user: User = Depends(get_current_user),
) -> ReceiptAnalysis:
    """Extract expense fields from receipt text, a photo, or a PDF.

    The endpoint is authenticated so uploaded receipts are not publicly
    accessible. Local extraction works without an AI key; Ollama is used when
    configured and reachable.
    """

    del current_user  # Authentication is intentionally required, not user-specific.
    if file is None and not (text or "").strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Send a receipt file or receipt text.",
        )

    file_bytes = b""
    filename = file.filename if file else None
    content_type = file.content_type if file else None
    if file is not None:
        file_bytes = await file.read()
        max_bytes = max(1, settings.AI_MAX_UPLOAD_MB) * 1024 * 1024
        if len(file_bytes) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=f"Receipt files must be smaller than {settings.AI_MAX_UPLOAD_MB} MB.",
            )

    return await run_in_threadpool(
        analyze_receipt_content,
        file_bytes=file_bytes,
        filename=filename,
        content_type=content_type,
        supplied_text=text,
    )