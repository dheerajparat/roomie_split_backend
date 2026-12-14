"""Unit tests for GeminiRoomToolkit fixes (context keys, authz checks, deny_settlement schema)."""

from datetime import date, datetime, timezone

from app.modules.ai.schemas import AiChatRequest, AiPendingAction
from app.modules.ai.tools import GeminiRoomToolkit
from app.modules.balances.schemas import BalanceSummary, MemberBalance
from app.modules.expenses.models import Expense, ExpenseSplit
from app.modules.rooms.models import Room
from app.modules.settlements.models import Settlement
from app.modules.users.models import User
from app.modules.users.schemas import UserOut
from app.services.ai_assistant import build_room_financial_context


def _sample_context():
    u1 = User(
        id=1,
        email="u1@example.com",
        username="u1",
        full_name="User One",
        hashed_password="h",
        upi_verified=False,
        is_active=True,
        email_verified=False,
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    u2 = User(
        id=2,
        email="u2@example.com",
        username="u2",
        full_name="User Two",
        hashed_password="h",
        upi_verified=False,
        is_active=True,
        email_verified=False,
        role="user",
        created_at=datetime.now(timezone.utc),
    )
    room = Room(id=10, name="Test Room", created_by_id=1, monthly_budget=10000.0)
    today = date.today()
    e1 = Expense(
        id=101,
        room_id=10,
        room=room,
        title="Electricity Bill",
        amount=1200.0,
        category="Utilities",
        expense_date=today,
        paid_by_id=1,
        payer=u1,
        splits=[
            ExpenseSplit(id=1, expense_id=101, user_id=1, share_amount=600.0, user=u1),
            ExpenseSplit(id=2, expense_id=101, user_id=2, share_amount=600.0, user=u2),
        ],
    )
    e2 = Expense(
        id=102,
        room_id=10,
        room=room,
        title="Electricity Bill",
        amount=1200.0,
        category="Utilities",
        expense_date=today,
        paid_by_id=2,
        payer=u2,
        splits=[
            ExpenseSplit(id=3, expense_id=102, user_id=1, share_amount=600.0, user=u1),
            ExpenseSplit(id=4, expense_id=102, user_id=2, share_amount=600.0, user=u2),
        ],
    )
    e3 = Expense(
        id=103,
        room_id=10,
        room=room,
        title="Milk",
        amount=50.0,
        category="Groceries",
        expense_date=today,
        paid_by_id=1,
        payer=u1,
        splits=[],
    )
    e4 = Expense(
        id=104,
        room_id=10,
        room=room,
        title="Snacks Box",
        amount=100.0,
        category="Food & Dining",
        expense_date=today,
        paid_by_id=1,
        payer=u1,
        splits=[],
    )
    e5 = Expense(
        id=105,
        room_id=10,
        room=room,
        title="Tea",
        amount=80.0,
        category="Food & Dining",
        expense_date=today,
        paid_by_id=2,
        payer=u2,
        splits=[],
    )
    e6 = Expense(
        id=106,
        room_id=10,
        room=room,
        title="Party Feast",
        amount=6000.0,
        category="Food & Dining",
        expense_date=today,
        paid_by_id=1,
        payer=u1,
        splits=[],
    )
    s1 = Settlement(
        id=55,
        room_id=10,
        payer_id=2,
        receiver_id=1,
        amount=300.0,
        status="PENDING",
        is_verified=False,
        payer=u2,
        receiver=u1,
        settled_at=datetime.now(timezone.utc),
    )
    balances = BalanceSummary(
        room_id=10,
        total_room_expenses=8630.0,
        member_balances=[
            MemberBalance(user_id=1, user=UserOut.model_validate(u1), total_paid=7350.0, total_share=1200.0, net_balance=6150.0),
            MemberBalance(user_id=2, user=UserOut.model_validate(u2), total_paid=1280.0, total_share=1200.0, net_balance=80.0),
        ],
        suggested_settlements=[],
    )
    member_rows = [
        {"id": 1, "name": u1.full_name, "username": u1.username, "email": u1.email, "upi_id": None},
        {"id": 2, "name": u2.full_name, "username": u2.username, "email": u2.email, "upi_id": None},
    ]
    ctx = build_room_financial_context(
        room=room,
        member_rows=member_rows,
        all_expenses=[e1, e2, e3, e4, e5, e6],
        balances=balances,
        settlements=[s1],
        current_user=u1,
        today=today,
    )
    return u1, u2, ctx


def test_ai_tools_budget_diagnostics_and_rent_hike_no_keyerrors():
    u1, u2, ctx = _sample_context()
    req = AiChatRequest(room_id=10, message="Run diagnostics")
    toolkit = GeminiRoomToolkit(request=req, db=None, ctx=ctx, is_hindi=False)  # type: ignore[arg-type]

    trends = toolkit.execute("get_budget_and_trends", {})
    assert "recurring_bills" in trends
    assert "electricity" in trends["recurring_bills"]
    assert trends["recurring_bills"]["electricity"]["this_month"] == 2400.0

    diag = toolkit.execute("run_room_diagnostics", {})
    assert len(diag["duplicate_candidates"]) >= 1
    assert len(diag["spending_outliers"]) >= 1

    # No rent expenses in room -> should return 0 current_rent instead of KeyError
    rent_sim = toolkit.execute("calculate_and_simulate", {"mode": "rent_hike", "amount": 1000})
    assert rent_sim["current_rent"] == 0.0
    assert rent_sim["new_rent"] == 1000.0

    # Invalid explicit expense_id must not fall back to deleting another expense
    bad_del = toolkit.execute("prepare_room_action", {"action_type": "delete_expense", "expense_id": 99999})
    assert "error" in bad_del

    # User 2 cannot prepare update_expense for User 1's expense when not room creator
    ctx_u2 = dict(ctx)
    ctx_u2["current_user"] = u2
    tk_u2 = GeminiRoomToolkit(request=req, db=None, ctx=ctx_u2, is_hindi=False)  # type: ignore[arg-type]
    unauth_upd = tk_u2.execute("prepare_room_action", {"action_type": "update_expense", "expense_id": 103, "category": "Snacks"})
    assert "error" in unauth_upd

    # User 1 can prepare deny_settlement and AiPendingAction schema accepts it
    deny_res = toolkit.execute("prepare_room_action", {"action_type": "deny_settlement", "settlement_id": 55, "notes": "Not received"})
    assert deny_res["status"] == "awaiting_user_confirmation"
    assert toolkit.pending_action is not None
    validated = AiPendingAction.model_validate(toolkit.pending_action.model_dump())
    assert validated.action_type == "deny_settlement"
