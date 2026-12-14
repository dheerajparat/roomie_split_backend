"""Application-wide constants and domain enumerations."""

from enum import Enum


class UserRole(str, Enum):
    USER = "user"
    ADMIN = "admin"


class RoomRole(str, Enum):
    ADMIN = "ADMIN"
    MEMBER = "MEMBER"


class MembershipStatus(str, Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"


class JoinRequestStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class SettlementStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    DENIED = "DENIED"
    CANCELLED = "CANCELLED"


class PaymentMode(str, Enum):
    ONLINE_UPI = "ONLINE_UPI"
    OFFLINE_CASH = "OFFLINE_CASH"


class SplitType(str, Enum):
    EQUAL = "EQUAL"
    EXACT = "EXACT"
    UNEQUAL = "UNEQUAL"
    PERCENTAGE = "PERCENTAGE"
    WEIGHTED = "WEIGHTED"


class ExpenseApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class DisputeStatus(str, Enum):
    OPEN = "OPEN"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"


class RecurringFrequency(str, Enum):
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    YEARLY = "YEARLY"
    CUSTOM = "CUSTOM"


class NotificationCategory(str, Enum):
    INVITE = "INVITE"
    EXPENSE = "EXPENSE"
    SETTLEMENT = "SETTLEMENT"
    BUDGET_ALERT = "BUDGET_ALERT"
    REMINDER = "REMINDER"
    SYSTEM = "SYSTEM"


EXPENSE_CATEGORIES: tuple[str, ...] = (
    "Groceries",
    "Vegetables",
    "Food & Dining",
    "Utilities",
    "Rent",
    "Household",
    "Snacks",
    "Other",
)

ALLOWED_RECEIPT_MIME_TYPES: frozenset[str] = frozenset(
    {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/webp",
        "image/gif",
    }
)

TOKEN_TYPE_ACCESS = "access"
TOKEN_TYPE_REFRESH = "refresh"

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128

COMMON_WEAK_PASSWORDS: frozenset[str] = frozenset(
    {
        "password",
        "password1",
        "password123",
        "12345678",
        "123456789",
        "qwerty123",
        "admin123",
        "welcome123",
        "letmein123",
        "roomie123",
    }
)
