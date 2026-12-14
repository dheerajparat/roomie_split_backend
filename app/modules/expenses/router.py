"""Expenses HTTP router (CRUD, duplicates, history, approvals, comments, attachments, disputes, templates, recurring)."""

from datetime import date
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.constants import ALLOWED_RECEIPT_MIME_TYPES
from app.core.exceptions import ValidationError
from app.db.session import get_db
from app.modules.expenses.schemas import (
    ExpenseAttachmentOut,
    ExpenseCommentCreate,
    ExpenseCommentOut,
    ExpenseCreate,
    ExpenseDisputeCreate,
    ExpenseDisputeOut,
    ExpenseDisputeResolve,
    ExpenseHistoryOut,
    ExpenseOut,
    ExpenseUpdate,
    RecurringExpenseCreate,
    RecurringExpenseOut,
    SplitTemplateCreate,
    SplitTemplateOut,
)
from app.modules.expenses.service import ExpenseService
from app.modules.receipts.service import read_upload_bounded
from app.modules.users.models import User
from app.services.gemini_ai import sniff_mime_type
from app.shared.pagination import PaginationParams
from app.shared.permissions import get_current_user

router = APIRouter(prefix="/rooms", tags=["expenses"])


@router.post("/{room_id}/expenses", response_model=ExpenseOut, status_code=status.HTTP_201_CREATED)
def create_expense(
    room_id: int,
    expense_in: ExpenseCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).create_expense(room_id, expense_in, current_user)


@router.get("/{room_id}/expenses", response_model=List[ExpenseOut])
def list_expenses(
    room_id: int,
    category: Optional[str] = None,
    search: Optional[str] = None,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    paid_by_id: Optional[int] = Query(default=None, gt=0),
    sort_by: str = Query(default="date_desc", pattern="^(date_desc|date_asc|amount_desc|amount_asc)$"),
    pagination: PaginationParams = Depends(),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).list_expenses(
        room_id,
        current_user,
        category=category,
        search=search,
        date_from=date_from,
        date_to=date_to,
        paid_by_id=paid_by_id,
        sort_by=sort_by,
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.put("/{room_id}/expenses/{expense_id}", response_model=ExpenseOut)
def update_expense(
    room_id: int,
    expense_id: int,
    expense_in: ExpenseUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).update_expense(
        room_id, expense_id, expense_in, current_user
    )


@router.delete("/{room_id}/expenses/{expense_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_expense(
    room_id: int,
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    ExpenseService(db).delete_expense(room_id, expense_id, current_user)
    return None


@router.post("/{room_id}/expenses/{expense_id}/duplicate", response_model=ExpenseOut, status_code=status.HTTP_201_CREATED)
def duplicate_expense(
    room_id: int,
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).duplicate_expense(room_id, expense_id, current_user)


@router.post("/{room_id}/expenses/{expense_id}/approve", response_model=ExpenseOut)
def approve_expense(
    room_id: int,
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).set_approval_status(room_id, expense_id, approved=True, current_user=current_user)


@router.post("/{room_id}/expenses/{expense_id}/reject", response_model=ExpenseOut)
def reject_expense(
    room_id: int,
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).set_approval_status(room_id, expense_id, approved=False, current_user=current_user)


@router.get("/{room_id}/expenses/{expense_id}/history", response_model=List[ExpenseHistoryOut])
def get_expense_history(
    room_id: int,
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).get_history(room_id, expense_id, current_user)


@router.post("/{room_id}/expenses/{expense_id}/comments", response_model=ExpenseCommentOut, status_code=status.HTTP_201_CREATED)
def add_expense_comment(
    room_id: int,
    expense_id: int,
    payload: ExpenseCommentCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).add_comment(room_id, expense_id, payload.body, current_user)


@router.get("/{room_id}/expenses/{expense_id}/comments", response_model=List[ExpenseCommentOut])
def list_expense_comments(
    room_id: int,
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).list_comments(room_id, expense_id, current_user)


@router.post("/{room_id}/expenses/{expense_id}/attachments", response_model=ExpenseAttachmentOut, status_code=status.HTTP_201_CREATED)
async def upload_expense_attachment(
    room_id: int,
    expense_id: int,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    data = await read_upload_bounded(file, settings.max_upload_bytes)
    if not data:
        raise ValidationError("Empty attachment.")
    sniffed = sniff_mime_type(data, file.content_type)
    if sniffed not in ALLOWED_RECEIPT_MIME_TYPES:
        raise ValidationError("Attachment must be a valid PDF or image.")
    return ExpenseService(db).add_attachment(
        room_id=room_id,
        expense_id=expense_id,
        filename=file.filename or "attachment",
        content_type=sniffed,
        data=data,
        current_user=current_user,
    )


@router.get("/{room_id}/expenses/{expense_id}/attachments", response_model=List[ExpenseAttachmentOut])
def list_expense_attachments(
    room_id: int,
    expense_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).list_attachments(room_id, expense_id, current_user)


@router.post("/{room_id}/expenses/{expense_id}/disputes", response_model=ExpenseDisputeOut, status_code=status.HTTP_201_CREATED)
def raise_expense_dispute(
    room_id: int,
    expense_id: int,
    payload: ExpenseDisputeCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).raise_dispute(room_id, expense_id, payload.reason, current_user)


@router.post("/{room_id}/expenses/{expense_id}/disputes/{dispute_id}/resolve", response_model=ExpenseDisputeOut)
def resolve_expense_dispute(
    room_id: int,
    expense_id: int,
    dispute_id: int,
    payload: ExpenseDisputeResolve,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).resolve_dispute(room_id, expense_id, dispute_id, payload, current_user)


@router.post("/{room_id}/split-templates", response_model=SplitTemplateOut, status_code=status.HTTP_201_CREATED)
def create_split_template(
    room_id: int,
    payload: SplitTemplateCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).create_split_template(room_id, payload, current_user)


@router.get("/{room_id}/split-templates", response_model=List[SplitTemplateOut])
def list_split_templates(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).list_split_templates(room_id, current_user)


@router.post("/{room_id}/recurring-expenses", response_model=RecurringExpenseOut, status_code=status.HTTP_201_CREATED)
def create_recurring_expense(
    room_id: int,
    payload: RecurringExpenseCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).create_recurring_expense(room_id, payload, current_user)


@router.get("/{room_id}/recurring-expenses", response_model=List[RecurringExpenseOut])
def list_recurring_expenses(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).list_recurring_expenses(room_id, current_user)


@router.post("/{room_id}/recurring-expenses/{recurring_id}/pause", response_model=RecurringExpenseOut)
def pause_recurring_expense(
    room_id: int,
    recurring_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).set_recurring_paused(room_id, recurring_id, paused=True, current_user=current_user)


@router.post("/{room_id}/recurring-expenses/{recurring_id}/resume", response_model=RecurringExpenseOut)
def resume_recurring_expense(
    room_id: int,
    recurring_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).set_recurring_paused(room_id, recurring_id, paused=False, current_user=current_user)


@router.post("/{room_id}/recurring-expenses/run-due", response_model=List[ExpenseOut])
def run_due_recurring_expenses(
    room_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return ExpenseService(db).run_due_recurring_expenses(room_id, current_user)
