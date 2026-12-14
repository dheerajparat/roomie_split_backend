"""Exact Decimal balance calculation (multi-payer, unequal splits, settlements) and greedy debt simplification."""

from decimal import Decimal
from typing import Dict, List

from sqlalchemy.orm import Session

from app.modules.balances.repository import BalanceRepository
from app.modules.balances.schemas import (
    BalanceSummary,
    DebtTransaction,
    MemberBalance,
)
from app.modules.users.models import User
from app.modules.users.schemas import UserOut
from app.shared.permissions import require_active_room_member
from app.shared.utils import to_decimal


class BalanceService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = BalanceRepository(db)

    def get_room_balances(self, room_id: int, user_id: int) -> BalanceSummary:
        require_active_room_member(self.db, room_id, user_id)
        return self.compute_room_balances(room_id)

    def compute_room_balances(self, room_id: int) -> BalanceSummary:
        memberships = self.repo.get_active_memberships(room_id)
        active_users: Dict[int, User] = {m.user.id: m.user for m in memberships}

        room = self.repo.get_room_with_creator(room_id)
        if room and room.creator and room.creator.id not in active_users:
            active_users[room.creator.id] = room.creator

        zero = Decimal("0.00")
        paid_amounts: Dict[int, Decimal] = {u_id: zero for u_id in active_users}
        share_amounts: Dict[int, Decimal] = {u_id: zero for u_id in active_users}
        settlement_adjustments: Dict[int, Decimal] = {u_id: zero for u_id in active_users}

        expenses = self.repo.get_room_expenses(room_id)
        total_room_expenses = zero

        for exp in expenses:
            exp_amount = to_decimal(
                exp.base_amount if getattr(exp, "base_amount", None) is not None else exp.amount
            )
            total_room_expenses += exp_amount

            payer_rows = getattr(exp, "payers", None) or []
            if payer_rows:
                for p in payer_rows:
                    p_amt = to_decimal(p.paid_amount)
                    paid_amounts[p.user_id] = paid_amounts.get(p.user_id, zero) + p_amt
                    if p.user_id not in active_users and p.user:
                        active_users[p.user_id] = p.user
            else:
                paid_amounts[exp.paid_by_id] = (
                    paid_amounts.get(exp.paid_by_id, zero) + exp_amount
                )
                if exp.paid_by_id not in active_users and exp.payer:
                    active_users[exp.paid_by_id] = exp.payer

            for split in exp.splits:
                split_amt = to_decimal(split.share_amount)
                share_amounts[split.user_id] = (
                    share_amounts.get(split.user_id, zero) + split_amt
                )
                if split.user_id not in active_users and split.user:
                    active_users[split.user_id] = split.user

        settlements = self.repo.get_verified_settlements(room_id)
        for s in settlements:
            s_amt = to_decimal(s.amount)
            settlement_adjustments[s.payer_id] = (
                settlement_adjustments.get(s.payer_id, zero) + s_amt
            )
            settlement_adjustments[s.receiver_id] = (
                settlement_adjustments.get(s.receiver_id, zero) - s_amt
            )

        member_balances: List[MemberBalance] = []
        net_map: Dict[int, Decimal] = {}

        for u_id, user in active_users.items():
            paid = paid_amounts.get(u_id, zero)
            share = share_amounts.get(u_id, zero)
            adj = settlement_adjustments.get(u_id, zero)
            net = paid - share + adj
            net_map[u_id] = net

            member_balances.append(
                MemberBalance(
                    user_id=u_id,
                    user=UserOut.model_validate(user),
                    total_paid=float(paid),
                    total_share=float(share),
                    net_balance=float(net),
                )
            )

        epsilon = Decimal("0.01")
        debtors: list[dict] = []
        creditors: list[dict] = []

        for u_id, net in net_map.items():
            if net <= -epsilon:
                debtors.append({"user_id": u_id, "amount": -net})
            elif net >= epsilon:
                creditors.append({"user_id": u_id, "amount": net})

        debtors.sort(key=lambda x: x["amount"], reverse=True)
        creditors.sort(key=lambda x: x["amount"], reverse=True)

        suggested_settlements: List[DebtTransaction] = []
        d_idx = 0
        c_idx = 0

        while d_idx < len(debtors) and c_idx < len(creditors):
            debtor = debtors[d_idx]
            creditor = creditors[c_idx]

            settle_amt = min(debtor["amount"], creditor["amount"])
            if settle_amt >= epsilon:
                suggested_settlements.append(
                    DebtTransaction(
                        from_user=UserOut.model_validate(active_users[debtor["user_id"]]),
                        to_user=UserOut.model_validate(active_users[creditor["user_id"]]),
                        amount=float(settle_amt),
                    )
                )

            debtor["amount"] -= settle_amt
            creditor["amount"] -= settle_amt

            if debtor["amount"] < epsilon:
                d_idx += 1
            if creditor["amount"] < epsilon:
                c_idx += 1

        return BalanceSummary(
            room_id=room_id,
            total_room_expenses=float(total_room_expenses),
            member_balances=member_balances,
            suggested_settlements=suggested_settlements,
        )


def compute_room_balances(db: Session, room_id: int) -> BalanceSummary:
    """Backward-compatible helper function delegating to BalanceService."""
    return BalanceService(db).compute_room_balances(room_id)
