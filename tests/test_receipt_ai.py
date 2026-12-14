from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.models.user import User
from app.services.gemini_ai import sniff_mime_type
import app.routers.ai as ai_router
import app.services.receipt_ai as receipt_ai
from app.services.receipt_ai import analyze_receipt_content
from app.services.upi import normalize_phone_number, validate_upi_id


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


def test_receipt_ai_rules_parse_hinglish_short_expense():
    result = analyze_receipt_content(supplied_text="sabzi 120 today")

    assert result.amount == 120
    assert result.category == "Vegetables"
    assert result.title is not None


def test_sniff_mime_type_detects_magic_bytes():
    assert sniff_mime_type(b"%PDF-1.7\n...", "application/octet-stream") == "application/pdf"
    assert sniff_mime_type(b"\x89PNG\r\n\x1a\n...", None) == "image/png"
    assert sniff_mime_type(b"\xff\xd8\xff\xe0...", "application/octet-stream") == "image/jpeg"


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


def test_receipt_ai_rules_parse_upi_screenshots_without_rupee_symbol():
    phonepe = analyze_receipt_content(
        supplied_text=(
            "Transaction Successful\n"
            "08:45 pm on 06 Dec 2026\n"
            "Paid to\n"
            "9876543210@ybl  240\n"
            "Banking Name: SHARMA VEGETABLES\n"
            "Debited from\n"
            "State Bank of India - 1234  240\n"
            "UTR: 634012345678"
        ),
        filename="Screenshot_20261206-204500_PhonePe.png",
    )
    assert phonepe.title == "SHARMA VEGETABLES"
    assert phonepe.amount == 240
    assert phonepe.category == "Vegetables"
    assert phonepe.expense_date.isoformat() == "2026-12-06"

    gpay = analyze_receipt_content(
        supplied_text=(
            "9:41\n"
            "Paid to\n"
            "Ramesh Dairy\n"
            "+91 98765 43210\n"
            "350\n"
            "Completed\n"
            "6 Dec, 20:15\n"
            "Google Pay • UPI"
        ),
        filename="Screenshot_20261206-201500_Google_Pay.png",
    )
    assert gpay.title == "Ramesh Dairy"
    assert gpay.amount == 350
    assert gpay.expense_date.month == 12
    assert gpay.expense_date.day == 6
    assert gpay.expense_date.year != 2020


def test_ai_split_exclusion_inclusion_and_natural_hinglish():
    dheeraj = User(id=1, email="d@example.com", username="dheeraj", full_name="Dheeraj Parat", hashed_password="x")
    rahul = User(id=2, email="r@example.com", username="rahul", full_name="Rahul Verma", hashed_password="x")
    amit = User(id=3, email="a@example.com", username="amit", full_name="Amit Sharma", hashed_password="x")
    member_rows = [
        {"id": 1, "name": dheeraj.full_name, "username": dheeraj.username, "email": dheeraj.email},
        {"id": 2, "name": rahul.full_name, "username": rahul.username, "email": rahul.email},
        {"id": 3, "name": amit.full_name, "username": amit.username, "email": amit.email},
    ]

    # Exclusion: "bas rahul ko chhor ke sabke liye"
    msg1 = "kal raat maine 600 ka khana mangwaya tha sabke liye bas rahul ko chhor ke"
    parsed1 = analyze_receipt_content(supplied_text=msg1)
    assert parsed1.amount == 600
    assert parsed1.title is not None
    payer1, splits1 = ai_router._extract_split_and_payer(msg1, member_rows, dheeraj)
    assert payer1 == "Dheeraj Parat"
    assert splits1 == ["Dheeraj Parat", "Amit Sharma"]

    # Inclusion: "bas mere aur rahul ke liye"
    msg2 = "swiggy se 450 ka pizza order kiya bas mere aur rahul ke liye"
    parsed2 = analyze_receipt_content(supplied_text=msg2)
    assert parsed2.amount == 450
    payer2, splits2 = ai_router._extract_split_and_payer(msg2, member_rows, dheeraj)
    assert payer2 is None
    assert splits2 == ["Dheeraj Parat", "Rahul Verma"]

    # Self-only
    _, splits3 = ai_router._extract_split_and_payer("sirf mere liye 120 coffee", member_rows, dheeraj)
    assert splits3 == ["Dheeraj Parat"]


def test_upi_validation_and_phone_normalization():
    ok = validate_upi_id("Dheeraj@okicici")
    assert ok.valid is True
    assert ok.verified is True
    assert ok.normalized == "dheeraj@okicici"
    assert "ICICI" in (ok.psp_name or "")

    bad = validate_upi_id("bad upi")
    assert bad.valid is False

    assert normalize_phone_number("+91 98765 43210") == "9876543210"
    assert normalize_phone_number("123") is None


def test_ai_chat_answers_questions_locally_and_accepts_long_history(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    client = TestClient(app)

    reg = client.post(
        "/api/auth/register",
        json={
            "email": "aichat@example.com",
            "username": "aichat",
            "full_name": "AI Chat User",
            "password": "RoomiePass1!",
        },
    )
    assert reg.status_code == 201
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    room_id = client.post(
        "/api/rooms",
        json={"name": "AI Flat"},
        headers=headers,
    ).json()["id"]

    exp = client.post(
        f"/api/rooms/{room_id}/expenses",
        json={"title": "Blinkit", "amount": 450, "category": "Groceries"},
        headers=headers,
    )
    assert exp.status_code == 201

    long_history = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"msg {i}"}
        for i in range(25)
    ]
    chat_q = client.post(
        "/api/ai/chat",
        json={
            "room_id": room_id,
            "message": "Total spent this month?",
            "history": long_history,
        },
        headers=headers,
    )
    assert chat_q.status_code == 200
    body = chat_q.json()
    assert body["intent"] == "answer"
    assert "450" in body["reply"]


def test_ai_chat_preserves_gemini_answer_intent(monkeypatch):
    from app.services import gemini_ai

    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(settings, "AI_PROVIDER", "auto")

    calls: list[dict] = []

    def fake_post(model, payload, *, api_key, timeout):
        calls.append(payload)
        if len(calls) == 1:
            return (
                {
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "get_balances_and_settlements",
                                            "args": {},
                                        }
                                    }
                                ],
                            }
                        }
                    ]
                },
                False,
            )
        return (
            {
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "text": "### Total Spending\n**Total:** `₹450.00`"
                                }
                            ],
                        }
                    }
                ]
            },
            False,
        )

    monkeypatch.setattr(gemini_ai, "_post_generate_content", fake_post)

    client = TestClient(app)
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "aichat2@example.com",
            "username": "aichat2",
            "full_name": "AI User Two",
            "password": "RoomiePass1!",
        },
    )
    headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    room_id = client.post(
        "/api/rooms",
        json={"name": "AI Flat 2"},
        headers=headers,
    ).json()["id"]

    res = client.post(
        "/api/ai/chat",
        json={"room_id": room_id, "message": "How much did we spend?"},
        headers=headers,
    )
    assert res.status_code == 200
    assert res.json()["intent"] == "answer"
    assert res.json()["provider"] == "gemini"
    assert "450" in res.json()["reply"]
    assert len(calls) == 2


def test_receipt_ai_parses_four_digit_amounts_and_hinglish_commands():
    r1 = analyze_receipt_content(supplied_text="Aaj ka ₹250 grocery expense add karo.")
    assert r1.amount == 250.0
    assert r1.category == "Groceries"
    assert r1.title == "Grocery"

    r2 = analyze_receipt_content(supplied_text="Rahul ne ₹500 electricity bill pay kiya, record karo.")
    assert r2.amount == 500.0
    assert r2.category == "Utilities"
    assert r2.title == "Electricity Bill"

    r3 = analyze_receipt_content(supplied_text="Mere ₹1200 rent expense ko 3 logon mein split karo.")
    assert r3.amount == 1200.0
    assert r3.category == "Rent"
    assert r3.title == "Rent"


def test_ai_chat_100_questions_and_actions_suite(monkeypatch):
    from datetime import date, timedelta

    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    client = TestClient(app)

    def reg_user(email, username, full_name):
        r = client.post(
            "/api/auth/register",
            json={
                "email": email,
                "username": username,
                "full_name": full_name,
                "password": "RoomiePass1!",
            },
        )
        assert r.status_code == 201, r.text
        return r.json()["user"]["id"], {"Authorization": f"Bearer {r.json()['access_token']}"}

    u1_id, h1 = reg_user("dheeraj_suite@example.com", "dheeraj_s", "Dheeraj Parat")
    u2_id, h2 = reg_user("rahul_suite@example.com", "rahul_s", "Rahul Verma")
    u3_id, h3 = reg_user("aman_suite@example.com", "aman_s", "Aman Gupta")

    room_id = client.post("/api/rooms", json={"name": "Suite Flat"}, headers=h1).json()["id"]
    for uname, uh in (("rahul_s", h2), ("aman_s", h3)):
        inv = client.post(f"/api/rooms/{room_id}/invite", json={"username_or_email": uname}, headers=h1)
        assert inv.status_code == 200
        client.post(f"/api/rooms/invitations/{inv.json()['id']}/respond", json={"action": "ACCEPT"}, headers=uh)

    today = date.today()
    last_m = today.replace(day=1) - timedelta(days=5)

    # Seed expenses across categories & months + duplicate pair
    for payload, hdr in [
        ({"title": "Monthly Rent", "amount": 9000, "category": "Rent", "expense_date": today.replace(day=1).isoformat()}, h1),
        ({"title": "Electricity Bill", "amount": 1200, "category": "Utilities", "expense_date": last_m.isoformat()}, h2),
        ({"title": "Blinkit Groceries", "amount": 500, "category": "Groceries", "expense_date": today.isoformat()}, h1),
        ({"title": "Blinkit Groceries", "amount": 500, "category": "Groceries", "expense_date": today.isoformat()}, h1),
        ({"title": "Swiggy Pizza", "amount": 600, "category": "Food & Dining", "expense_date": today.isoformat()}, h3),
        ({"title": "Solo Coffee", "amount": 150, "category": "Snacks", "expense_date": today.isoformat(), "split_user_ids": [u1_id]}, h1),
    ]:
        resp = client.post(f"/api/rooms/{room_id}/expenses", json=payload, headers=hdr)
        assert resp.status_code == 201, resp.text

    # Pending settlement from Aman to Dheeraj
    s_resp = client.post(f"/api/rooms/{room_id}/settle", json={"receiver_id": u1_id, "amount": 300}, headers=h3)
    assert s_resp.status_code == 201

    def ask(msg, hdr=h1):
        r = client.post("/api/ai/chat", json={"room_id": room_id, "message": msg}, headers=hdr)
        assert r.status_code == 200, r.text
        return r.json()

    # Budget API + AI set budget confirmation
    b_get = client.get(f"/api/rooms/{room_id}/budget", headers=h1)
    assert b_get.status_code == 200
    assert b_get.json()["monthly_budget"] is None

    set_b = ask("Monthly budget ₹15000 set karo")
    assert set_b["intent"] == "confirm_action"
    conf_b = client.post(
        "/api/ai/chat",
        json={"room_id": room_id, "message": "Confirm", "pending_action": set_b["pending_action"], "confirm": True},
        headers=h1,
    )
    assert conf_b.status_code == 200
    assert conf_b.json()["intent"] == "action_completed"
    assert client.get(f"/api/rooms/{room_id}/budget", headers=h1).json()["monthly_budget"] == 15000.0

    # Sample checks across all 10 categories
    assert "9,000" in ask("Sabse expensive transaction kaunsa tha?")["reply"]
    assert "400.00" in ask("₹1200 ka bill 3 roommates mein equally split karo.")["reply"]
    assert "800.00" in ask("₹2000 ka bill 4 logon mein split karo, lekin ek person ka share double hona chahiye.")["reply"]
    assert "166.67" in ask("Agar main ₹500 pay karta hoon toh baaki log kitna denge?")["reply"]
    assert "500.00" in ask("₹1000 ko 50% 30% 20% mein split karo")["reply"]
    assert "Rahul Verma" in ask("Agar main Rahul ko ₹500 de doon toh mera balance kya hoga?")["reply"]
    assert "2" in ask("Sabka hisaab clear karne ke liye minimum transactions kitni hongi?")["reply"]
    assert "15,000" in ask("Is month ka total budget kitna hai?")["reply"]
    assert "6,000" in ask("Agar daily ₹200 kharch karein toh monthly expense kitna hoga?")["reply"]
    assert "18,250" in ask("Agar hum daily ₹50 save karein toh yearly savings kitni hogi?")["reply"]
    assert "Electricity" in ask("Last month ka electricity bill kitna tha?")["reply"]
    assert "Last 3 months" in ask("Pichhle 3 months ke electricity bills compare karo.")["reply"]
    assert "█" in ask("Monthly expense graph generate karo.")["reply"]
    assert "6-Month Financial Report" in ask("Pichhle 6 months ka financial report banao.")["reply"]
    assert "Blinkit Groceries" in ask("Duplicate transactions identify karo.")["reply"]
    assert "Financial Health Report" in ask("Hamare group ka complete financial health report banao.")["reply"]
    assert "11,000" in ask("Agar rent ₹2000 increase ho jaye toh sabka share kitna hoga?")["reply"]

    # Export CSV & Payment Reminder
    exp_res = ask("Is month ke saare expenses export karo.")
    assert exp_res["export_data"] and "Monthly Rent" in exp_res["export_data"]
    rem_res = ask("Rahul ko pending payment reminder bhejo.")
    assert rem_res["share_text"] and "Rahul" in rem_res["share_text"]

    # Recategorize grocery ₹500 to Food & Dining + confirm
    move_res = ask("₹500 grocery expense ko food category mein move karo.")
    assert move_res["intent"] == "confirm_action"
    assert move_res["pending_action"]["action_type"] == "update_expense"
    move_conf = client.post(
        "/api/ai/chat",
        json={"room_id": room_id, "message": "yes", "pending_action": move_res["pending_action"], "confirm": True},
        headers=h1,
    )
    assert move_conf.status_code == 200
    assert "Food & Dining" in move_conf.json()["reply"]

    # Verify Aman's ₹300 settlement via chat
    ver_res = ask("Aman ko ₹300 payment received mark karo.")
    assert ver_res["intent"] == "confirm_action"
    assert ver_res["pending_action"]["action_type"] == "verify_settlement"
    ver_conf = client.post(
        "/api/ai/chat",
        json={"room_id": room_id, "message": "Confirm", "pending_action": ver_res["pending_action"], "confirm": True},
        headers=h1,
    )
    assert ver_conf.status_code == 200
    assert ver_conf.json()["intent"] == "action_completed"

    # Delete last transaction + confirm
    del_res = ask("Last transaction delete karo.")
    assert del_res["intent"] == "confirm_action"
    assert del_res["pending_action"]["action_type"] == "delete_expense"
    del_conf = client.post(
        "/api/ai/chat",
        json={"room_id": room_id, "message": "Confirm", "pending_action": del_res["pending_action"], "confirm": True},
        headers=h1,
    )
    assert del_conf.status_code == 200
    assert del_conf.json()["intent"] == "action_completed"


def test_settlement_online_offline_approve_and_deny_flow(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    client = TestClient(app)

    ram = client.post(
        "/api/auth/register",
        json={
            "email": "ram@example.com",
            "username": "ram_user",
            "full_name": "Ram Sharma",
            "password": "RoomiePass1!",
            "upi_id": "ram@okicici",
        },
    ).json()
    shyam = client.post(
        "/api/auth/register",
        json={
            "email": "shyam@example.com",
            "username": "shyam_user",
            "full_name": "Shyam Verma",
            "password": "RoomiePass1!",
        },
    ).json()
    h_ram = {"Authorization": f"Bearer {ram['access_token']}"}
    h_shyam = {"Authorization": f"Bearer {shyam['access_token']}"}

    room_id = client.post("/api/rooms", json={"name": "Hostel 12"}, headers=h_ram).json()["id"]
    client.post(f"/api/rooms/{room_id}/invite", json={"username_or_email": "shyam_user"}, headers=h_ram)
    inv_id = client.get("/api/rooms/invitations/pending", headers=h_shyam).json()[0]["membership_id"]
    client.post(f"/api/rooms/invitations/{inv_id}/respond", json={"action": "ACCEPT"}, headers=h_shyam)

    # Ram paid ₹1000 split equally -> Shyam owes Ram ₹500
    client.post(
        f"/api/rooms/{room_id}/expenses",
        json={"title": "Wifi Bill", "amount": 1000.0, "category": "Utilities"},
        headers=h_ram,
    )

    # 1. Shyam marks an ONLINE_UPI payment -> Ram receives notification
    s1 = client.post(
        f"/api/rooms/{room_id}/settle",
        json={
            "receiver_id": ram["user"]["id"],
            "amount": 500.0,
            "payment_mode": "ONLINE_UPI",
            "notes": "Paid via UPI app",
        },
        headers=h_shyam,
    )
    assert s1.status_code == 201
    s1_id = s1.json()["id"]
    assert s1.json()["status"] == "PENDING"
    assert s1.json()["payment_mode"] == "ONLINE_UPI"

    pending_ram = client.get("/api/rooms/settlements/pending", headers=h_ram).json()
    assert len(pending_ram) == 1
    assert pending_ram[0]["settlement_id"] == s1_id
    assert pending_ram[0]["payment_mode"] == "ONLINE_UPI"

    # 2. Ram denies settlement because payment did not arrive
    deny_res = client.post(
        f"/api/rooms/{room_id}/settlements/{s1_id}/deny",
        json={"reason": "Payment not received in bank"},
        headers=h_ram,
    )
    assert deny_res.status_code == 200
    assert deny_res.json()["status"] == "DENIED"
    assert deny_res.json()["is_verified"] is False
    assert client.get("/api/rooms/settlements/pending", headers=h_ram).json() == []
    denied_shyam = client.get("/api/rooms/settlements/denied", headers=h_shyam).json()
    assert len(denied_shyam) == 1
    assert denied_shyam[0]["status"] == "DENIED"

    # Denied settlement cannot be approved afterward and balance still owes ₹500
    assert client.post(f"/api/rooms/{room_id}/settlements/{s1_id}/verify", headers=h_ram).status_code == 400
    bal_before = client.get(f"/api/rooms/{room_id}/balances", headers=h_shyam).json()
    assert bal_before["suggested_settlements"][0]["amount"] == 500.0

    # 3. Shyam submits OFFLINE_CASH payment and Ram approves -> balances settle to 0
    s2 = client.post(
        f"/api/rooms/{room_id}/settle",
        json={
            "receiver_id": ram["user"]["id"],
            "amount": 500.0,
            "payment_mode": "OFFLINE_CASH",
            "notes": "Handed cash in room",
        },
        headers=h_shyam,
    )
    assert s2.status_code == 201
    s2_id = s2.json()["id"]
    verify_res = client.post(f"/api/rooms/{room_id}/settlements/{s2_id}/verify", headers=h_ram)
    assert verify_res.status_code == 200
    assert verify_res.json()["status"] == "APPROVED"
    assert verify_res.json()["is_verified"] is True

    bal_after = client.get(f"/api/rooms/{room_id}/balances", headers=h_shyam).json()
    assert bal_after["suggested_settlements"] == []


def test_rice_1125rs_paid_by_dheeraj_not_include_gulshan(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    client = TestClient(app)

    dheeraj = client.post(
        "/api/auth/register",
        json={
            "email": "dheeraj@example.com",
            "username": "dheeraj",
            "full_name": "Dheeraj",
            "password": "RoomiePass1!",
        },
    ).json()
    gulshan = client.post(
        "/api/auth/register",
        json={
            "email": "gulshan@example.com",
            "username": "gulshan",
            "full_name": "Gulshan",
            "password": "RoomiePass1!",
        },
    ).json()
    aman = client.post(
        "/api/auth/register",
        json={
            "email": "aman2@example.com",
            "username": "aman2",
            "full_name": "Aman",
            "password": "RoomiePass1!",
        },
    ).json()

    h_d = {"Authorization": f"Bearer {dheeraj['access_token']}"}
    h_g = {"Authorization": f"Bearer {gulshan['access_token']}"}
    h_a = {"Authorization": f"Bearer {aman['access_token']}"}

    room_id = client.post("/api/rooms", json={"name": "Hostel B"}, headers=h_d).json()["id"]
    for uname, h_u in [("gulshan", h_g), ("aman2", h_a)]:
        client.post(f"/api/rooms/{room_id}/invite", json={"username_or_email": uname}, headers=h_d)
        inv_id = client.get("/api/rooms/invitations/pending", headers=h_u).json()[0]["membership_id"]
        client.post(f"/api/rooms/invitations/{inv_id}/respond", json={"action": "ACCEPT"}, headers=h_u)

    res = client.post(
        "/api/ai/chat",
        json={
            "room_id": room_id,
            "message": "1125rs rice paid by dheeraj and not include gulshan",
        },
        headers=h_a,
    )
    assert res.status_code == 200
    body = res.json()
    assert body["intent"] == "create_expense", body
    draft = body["draft"]
    assert draft["title"] == "Rice"
    assert draft["amount"] == 1125.0
    assert draft["category"] == "Groceries"
    assert draft["paid_by_name"] == "Dheeraj"
    assert "Dheeraj" in draft["split_with_names"]
    assert "Aman" in draft["split_with_names"]
    assert "Gulshan" not in draft["split_with_names"]


def test_receipt_analyze_pdf_and_image_uploads(monkeypatch):
    from app.services import gemini_ai

    client = TestClient(app)
    reg = client.post(
        "/api/auth/register",
        json={
            "email": "pdfuser@example.com",
            "username": "pdfuser",
            "full_name": "PDF User",
            "password": "RoomiePass1!",
        },
    ).json()
    headers = {"Authorization": f"Bearer {reg['access_token']}"}

    # 1. Valid minimal PDF upload with selectable text (computed xref offsets)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    stream_text = b"BT /F1 12 Tf 20 200 Td (Electricity Bill Total Amount Rs. 1420 Date: 08 Dec 2026) Tj ET"
    objs = [
        b"1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n",
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n",
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>endobj\n",
        f"4 0 obj<< /Length {len(stream_text)} >>stream\n".encode() + stream_text + b"\nendstream endobj\n",
        b"5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj\n",
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        buf.extend(f"{off:010d} 00000 n \n".encode())
    buf.extend(f"trailer<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF".encode())
    pdf_bytes = bytes(buf)
    res_pdf = client.post(
        "/api/ai/receipt/analyze",
        files={"file": ("bill.pdf", pdf_bytes, "application/pdf")},
        headers=headers,
    )
    assert res_pdf.status_code == 200
    body_pdf = res_pdf.json()
    assert body_pdf["amount"] == 1420.0
    assert body_pdf["category"] == "Utilities"
    assert "rules+pdf" in body_pdf["provider"]

    # 2. Image / Scanned PDF upload with Gemini Multimodal enabled
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(settings, "AI_PROVIDER", "auto")
    captured_mime = []

    def fake_gemini_json(prompt, *, file_bytes=b"", mime_type=None):
        captured_mime.append((mime_type, len(file_bytes)))
        return {
            "title": "Blinkit",
            "amount": 645.0,
            "category": "Groceries",
            "expense_date": "2026-12-10",
            "description": "Vegetables & Dairy",
            "detected_items": ["Milk 60", "Paneer 110"],
        }

    monkeypatch.setattr(receipt_ai, "gemini_json", fake_gemini_json)
    # Also ensure gemini_enabled reads settings.GEMINI_API_KEY cleanly
    assert gemini_ai.gemini_enabled() is True

    fake_jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
    res_img = client.post(
        "/api/ai/receipt/analyze",
        files={"file": ("photo.bin", fake_jpeg, "application/octet-stream")},
        headers=headers,
    )
    assert res_img.status_code == 200
    body_img = res_img.json()
    assert body_img["provider"] == "gemini"
    assert body_img["title"] == "Blinkit"
    assert body_img["amount"] == 645.0
    assert captured_mime[0][0] == "image/jpeg"
