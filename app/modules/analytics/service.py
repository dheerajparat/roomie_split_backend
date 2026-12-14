"""Business logic for room analytics, date-range reports, CSV export, and PDF report export."""

from collections import defaultdict
import csv
from datetime import date, timedelta
from decimal import Decimal
import io

from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.modules.analytics.repository import AnalyticsRepository
from app.modules.analytics.schemas import (
    CategoryBreakdownItem,
    MonthlyTrendItem,
    RoomAnalyticsSummary,
    SpenderBreakdownItem,
)
from app.shared.permissions import require_active_room_member
from app.shared.utils import parse_category_budgets, round_money, to_decimal


def _build_minimal_pdf(lines: list[str]) -> bytes:
    """Build a valid single-page Helvetica PDF document without external binaries."""
    def _esc(s: str) -> str:
        ascii_s = s.encode("ascii", errors="replace").decode("ascii")
        return ascii_s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    text_ops = ["BT", "/F1 11 Tf", "40 770 Td", "14 TL"]
    for idx, line in enumerate(lines[:48]):
        if idx == 0:
            text_ops.append(f"({_esc(line)}) Tj")
        else:
            text_ops.append(f"T* ({_esc(line)}) Tj")
    text_ops.append("ET")
    stream = "\n".join(text_ops).encode("ascii")

    objs = [
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n",
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n",
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>endobj\n",
        f"4 0 obj<< /Length {len(stream)} >>stream\n".encode("ascii") + stream + b"\nendstream endobj\n",
        b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(f"trailer<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode("ascii"))
    return bytes(buf)


class AnalyticsService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = AnalyticsRepository(db)

    def get_room_analytics(
        self,
        room_id: int,
        user_id: int,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> RoomAnalyticsSummary:
        require_active_room_member(self.db, room_id, user_id)
        room = self.repo.get_room(room_id)
        if room is None:
            raise NotFoundError("Room not found")

        expenses = self.repo.get_room_expenses(
            room_id, date_from=date_from, date_to=date_to
        )
        today = date.today()
        cur_ym = (today.year, today.month)
        prev_year = today.year - 1 if today.month == 1 else today.year
        prev_month = 12 if today.month == 1 else today.month - 1
        last_ym = (prev_year, prev_month)

        total_spent = Decimal("0.00")
        this_month_spent = Decimal("0.00")
        last_month_spent = Decimal("0.00")
        cat_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
        cat_counts: dict[str, int] = defaultdict(int)
        monthly_totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
        monthly_counts: dict[str, int] = defaultdict(int)
        spender_totals: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))
        spender_counts: dict[int, int] = defaultdict(int)
        spender_names: dict[int, str] = {}

        for exp in expenses:
            amt = to_decimal(exp.base_amount or exp.amount)
            total_spent += amt
            ym = (exp.expense_date.year, exp.expense_date.month)
            if ym == cur_ym:
                this_month_spent += amt
            elif ym == last_ym:
                last_month_spent += amt

            cat_totals[exp.category] += amt
            cat_counts[exp.category] += 1

            month_key = exp.expense_date.strftime("%Y-%m")
            monthly_totals[month_key] += amt
            monthly_counts[month_key] += 1

            spender_totals[exp.paid_by_id] += amt
            spender_counts[exp.paid_by_id] += 1
            if exp.payer:
                spender_names[exp.paid_by_id] = exp.payer.full_name

        categories = [
            CategoryBreakdownItem(
                category=cat,
                amount=float(amt),
                count=cat_counts[cat],
                share_percent=round(float(amt / total_spent * Decimal("100")), 1)
                if total_spent > Decimal("0.00")
                else 0.0,
            )
            for cat, amt in sorted(cat_totals.items(), key=lambda x: -x[1])
        ]

        monthly_trend = [
            MonthlyTrendItem(
                month=m,
                total=float(monthly_totals[m]),
                count=monthly_counts[m],
            )
            for m in sorted(monthly_totals.keys())[-6:]
        ]

        top_spenders = [
            SpenderBreakdownItem(
                user_id=uid,
                full_name=spender_names.get(uid, f"User {uid}"),
                total_paid=float(amt),
                expense_count=spender_counts[uid],
            )
            for uid, amt in sorted(spender_totals.items(), key=lambda x: -x[1])
        ]

        monthly_budget_f = float(to_decimal(room.monthly_budget)) if room.monthly_budget is not None else None
        budget_used_pct = (
            round(float(this_month_spent) / monthly_budget_f * 100.0, 1)
            if monthly_budget_f and monthly_budget_f > 0
            else None
        )

        return RoomAnalyticsSummary(
            room_id=room_id,
            total_spent=float(total_spent),
            expense_count=len(expenses),
            this_month_spent=float(this_month_spent),
            last_month_spent=float(last_month_spent),
            monthly_budget=monthly_budget_f,
            budget_used_percent=budget_used_pct,
            categories=categories,
            monthly_trend=monthly_trend,
            top_spenders=top_spenders,
            category_budgets=parse_category_budgets(room.category_budgets_json),
        )

    def get_weekly_report(self, room_id: int, user_id: int) -> RoomAnalyticsSummary:
        today = date.today()
        return self.get_room_analytics(
            room_id, user_id, date_from=today - timedelta(days=6), date_to=today
        )

    def export_csv(
        self,
        room_id: int,
        user_id: int,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> str:
        require_active_room_member(self.db, room_id, user_id)
        expenses = self.repo.get_room_expenses(
            room_id, date_from=date_from, date_to=date_to
        )
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["ID", "Date", "Title", "Category", "Currency", "Amount", "BaseAmount", "PaidBy"])
        for e in expenses:
            writer.writerow([
                e.id,
                e.expense_date.isoformat(),
                e.title,
                e.category,
                getattr(e, "currency", "INR"),
                f"{to_decimal(e.amount):.2f}",
                f"{to_decimal(e.base_amount or e.amount):.2f}",
                e.payer.full_name if e.payer else e.paid_by_id,
            ])
        return buf.getvalue()

    def export_pdf(
        self,
        room_id: int,
        user_id: int,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
    ) -> bytes:
        summary = self.get_room_analytics(
            room_id, user_id, date_from=date_from, date_to=date_to
        )
        room = self.repo.get_room(room_id)
        expenses = self.repo.get_room_expenses(
            room_id, date_from=date_from, date_to=date_to
        )
        lines = [
            f"RoomieSplit Financial Report - {room.name if room else f'Room {room_id}'}",
            f"Generated: {date.today().isoformat()} | Expenses: {summary.expense_count} | Total: INR {summary.total_spent:.2f}",
            f"This Month: INR {summary.this_month_spent:.2f} | Last Month: INR {summary.last_month_spent:.2f}",
            "--- Category Breakdown ---",
        ]
        for cat in summary.categories[:10]:
            lines.append(f"  {cat.category}: INR {cat.amount:.2f} ({cat.share_percent:.1f}%)")
        lines.append("--- Recent Expenses ---")
        for e in expenses[:20]:
            lines.append(
                f"  {e.expense_date.isoformat()} | {e.title[:28]} | {e.category} | INR {round_money(e.base_amount or e.amount):.2f}"
            )
        return _build_minimal_pdf(lines)
