from app.services.receipt_ai import analyze_receipt_content
from app.core.config import settings
import app.services.receipt_ai as receipt_ai


def test_receipt_ai_rules_extracts_common_invoice_fields():
    result = analyze_receipt_content(
        supplied_text=(
            "Blinkit Instant Delivery\n"
            "Date: 05 Dec 2026\n"
            "Milk 60.00\n"
            "Grand Total: ₹485.50"
        )
    )

    assert result.title == "Blinkit Instant Delivery"
    assert result.amount == 485.50
    assert result.category == "Groceries"
    assert result.expense_date.isoformat() == "2026-12-05"
    assert result.confidence == 1.0


def test_receipt_ai_is_safe_when_content_is_unreadable():
    result = analyze_receipt_content(filename="shared_receipt.jpg")

    assert result.provider == "rules-no-text"
    assert result.warning
    assert result.amount is None


def test_receipt_ai_rules_parse_conversational_expense_without_currency_symbol():
    result = analyze_receipt_content(
        supplied_text="I paid 450 to Blinkit today for groceries"
    )

    assert result.title == "Blinkit"
    assert result.amount == 450
    assert result.category == "Groceries"


def test_receipt_ai_uses_gemini_for_multilingual_input(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(settings, "AI_PROVIDER", "auto")
    monkeypatch.setattr(
        receipt_ai,
        "gemini_json",
        lambda *args, **kwargs: {
            "title": "दूध और सब्ज़ी",
            "amount": 240,
            "category": "Groceries",
            "expense_date": "2026-12-06",
            "description": "आज का किराना",
            "detected_items": ["दूध", "सब्ज़ी"],
            "language": "hi",
        },
    )

    result = analyze_receipt_content(supplied_text="दूध और सब्ज़ी 240 रुपये")

    assert result.provider == "gemini"
    assert result.language == "hi"
    assert result.amount == 240
    assert result.category == "Groceries"
