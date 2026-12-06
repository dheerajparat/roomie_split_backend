from app.services.receipt_ai import analyze_receipt_content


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