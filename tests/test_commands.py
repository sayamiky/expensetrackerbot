"""Tests for slash commands (no LLM involved)."""

import asyncio
from datetime import date, datetime, timedelta, timezone

from app.core.config import Settings
from app.schemas.expense import ExpenseAnalysis
from app.services import expense_log
from app.services.commands import handle_command, parse_amount
from app.services.expense_check import check_expense
from app.services.periods import today_local

SETTINGS = Settings(database_url="", timezone="Asia/Makassar")
CHAT = 7


def _seed(db_sessionmaker, name: str, total: int, category: str, day: date, status: str = "confirmed") -> int:
    analysis = ExpenseAnalysis.model_validate(
        {"intent": "expense_log", "items": [{"name": name, "total": total, "category": category}]}
    )
    checked = check_expense(analysis, day, "text", 0.5)

    async def run() -> int:
        async with db_sessionmaker() as session:
            receipt = await expense_log.create_receipt(session, CHAT, checked, source="text", status=status)
            return receipt.id

    return asyncio.run(run())


def run_command(db_sessionmaker, text: str):
    return asyncio.run(handle_command(db_sessionmaker, SETTINGS, CHAT, text))


def test_today_local_uses_wita():
    # 16:30 UTC on Nov 1 is already 00:30 on Nov 2 in WITA (UTC+8).
    now = datetime(2026, 11, 1, 16, 30, tzinfo=timezone.utc)
    assert today_local(SETTINGS.tz, now) == date(2026, 11, 2)


def test_parse_amount_variants():
    assert parse_amount("2000000") == 2_000_000
    assert parse_amount("2.000.000") == 2_000_000
    assert parse_amount("2jt") == 2_000_000
    assert parse_amount("1,5jt") == 1_500_000
    assert parse_amount("500rb") == 500_000
    assert parse_amount("Rp50k") == 50_000
    assert parse_amount("abc") is None


def test_history_lists_only_todays_confirmed_transactions(db_sessionmaker):
    today = today_local(SETTINGS.tz)
    first = _seed(db_sessionmaker, "Bensin", 50000, "transportation", today)
    second = _seed(db_sessionmaker, "Makan siang", 25000, "food", today)
    _seed(db_sessionmaker, "Draft", 99000, "other", today, status="pending")
    _seed(db_sessionmaker, "Kemarin", 10000, "snack", date(2020, 1, 1))

    text = run_command(db_sessionmaker, "/history").text
    assert f"#{first}" in text and f"#{second}" in text
    assert "Draft" not in text and "Kemarin" not in text
    assert "Total: Rp 75.000 (2 transaksi)" in text
    assert text.index("Bensin") < text.index("Makan siang")


def test_history_for_specific_date(db_sessionmaker):
    _seed(db_sessionmaker, "Kopi", 18000, "food", date(2026, 10, 30))
    text = run_command(db_sessionmaker, "/history 2026-10-30").text
    assert "Kopi" in text
    assert "Belum ada transaksi" in run_command(db_sessionmaker, "/history 2026-10-29").text
    assert "Format" in run_command(db_sessionmaker, "/history besok-lusa").text


def test_month_summary_shows_budget_progress(db_sessionmaker):
    today = today_local(SETTINGS.tz)
    _seed(db_sessionmaker, "Makan", 160000, "food", today)
    assert "diset Rp 200.000" in run_command(db_sessionmaker, "/budget food 200rb").text

    text = run_command(db_sessionmaker, "/month").text
    assert "Food: Rp 160.000 / Rp 200.000 (80%)" in text
    assert "Food: Rp 160.000 / Rp 200.000 (80%)" in run_command(db_sessionmaker, "/budget").text


def test_category_and_delete_commands(db_sessionmaker):
    receipt_id = _seed(db_sessionmaker, "Netflix", 65000, "entertainment", today_local(SETTINGS.tz))

    assert "Subscription" in run_command(db_sessionmaker, f"/category {receipt_id} subscription").text
    assert "Kategori tidak dikenal" in run_command(db_sessionmaker, f"/category {receipt_id} groceries").text
    assert "dihapus" in run_command(db_sessionmaker, f"/delete {receipt_id}").text
    assert "tidak ditemukan" in run_command(db_sessionmaker, f"/delete {receipt_id}").text


def test_export_returns_csv(db_sessionmaker):
    today = today_local(SETTINGS.tz)
    _seed(db_sessionmaker, "Sabun", 12000, "house", today)
    reply = run_command(db_sessionmaker, "/export")
    assert reply.document is not None
    filename, content = reply.document
    assert filename == f"expenses-{today:%Y-%m}.csv"
    assert "Sabun" in content.decode("utf-8-sig")


def test_unknown_command_shows_help(db_sessionmaker):
    assert "Perintah tidak dikenal" in run_command(db_sessionmaker, "/foo").text


def _seed_receipt(db_sessionmaker, status: str = "pending") -> int:
    analysis = ExpenseAnalysis.model_validate({
        "intent": "expense_log", "is_receipt": True, "merchant": "Toko", "confidence": 0.9,
        "items": [
            {"name": "Teh", "total": 10000, "category": "food"},
            {"name": "Sabun", "total": 30000, "category": "house"},
        ],
        "subtotal": 40000, "discount": 0, "tax": 4000, "total": 44000,
    })
    checked = check_expense(analysis, today_local(SETTINGS.tz), "photo", 0.5)

    async def run() -> int:
        async with db_sessionmaker() as session:
            receipt = await expense_log.create_receipt(session, CHAT, checked, source="photo", status=status)
            return receipt.id

    return asyncio.run(run())


def _load(db_sessionmaker, receipt_id: int):
    async def run():
        async with db_sessionmaker() as session:
            return await expense_log.get_receipt(session, CHAT, receipt_id)

    return asyncio.run(run())


def test_edit_item_price_recomputes_totals(db_sessionmaker):
    receipt_id = _seed_receipt(db_sessionmaker)

    reply = run_command(db_sessionmaker, f"/edit {receipt_id} 1 15rb")
    assert "1. Teh — Rp 15.000" in reply.text and "Total: Rp 49.000" in reply.text
    # Still a draft, so the Simpan/Batal buttons come back.
    assert f"confirm:{receipt_id}" in str(reply.reply_markup)

    receipt = _load(db_sessionmaker, receipt_id)
    assert (receipt.subtotal, receipt.tax, receipt.total) == (45000, 4000, 49000)
    assert sum(item.net_amount for item in receipt.items) == 49000


def test_edit_zero_removes_item_but_not_the_last(db_sessionmaker):
    receipt_id = _seed_receipt(db_sessionmaker, status="confirmed")

    reply = run_command(db_sessionmaker, f"/edit {receipt_id} 2 0")
    assert "Sabun" not in reply.text and "Total: Rp 14.000" in reply.text
    receipt = _load(db_sessionmaker, receipt_id)
    assert [item.name for item in receipt.items] == ["Teh"] and receipt.category == "food"

    assert "/delete" in run_command(db_sessionmaker, f"/edit {receipt_id} 1 0").text
    assert "tidak ada" in run_command(db_sessionmaker, f"/edit {receipt_id} 5 1000").text
    assert "Format:" in run_command(db_sessionmaker, "/edit 1 abc").text
    assert "tidak ditemukan" in run_command(db_sessionmaker, "/edit 999 1 1000").text


def test_edit_tax_discount_and_total(db_sessionmaker):
    receipt_id = _seed_receipt(db_sessionmaker)  # subtotal 40.000, tax 4.000

    assert "Total: Rp 46.000" in run_command(db_sessionmaker, f"/edit {receipt_id} pajak 6000").text
    assert "Total: Rp 41.000" in run_command(db_sessionmaker, f"/edit {receipt_id} diskon 5rb").text

    # A paid total above the subtotal becomes tax, below it becomes discount.
    run_command(db_sessionmaker, f"/edit {receipt_id} total 43.500")
    receipt = _load(db_sessionmaker, receipt_id)
    assert (receipt.subtotal, receipt.discount, receipt.tax, receipt.total) == (40000, 0, 3500, 43500)
    assert sum(item.net_amount for item in receipt.items) == 43500

    run_command(db_sessionmaker, f"/edit {receipt_id} TOTAL 38000")
    receipt = _load(db_sessionmaker, receipt_id)
    assert (receipt.discount, receipt.tax, receipt.total) == (2000, 0, 38000)

    assert "lebih besar" in run_command(db_sessionmaker, f"/edit {receipt_id} diskon 1jt").text
    assert "Format:" in run_command(db_sessionmaker, f"/edit {receipt_id} ongkir 5000").text


def test_week_and_month_attach_a_chart_but_today_does_not(db_sessionmaker):
    today = today_local(SETTINGS.tz)
    _seed(db_sessionmaker, "Makan", 30000, "food", today)
    _seed(db_sessionmaker, "Bensin", 20000, "transportation", today)

    for command in ("/week", "/month"):
        reply = run_command(db_sessionmaker, command)
        assert reply.photo is not None and reply.photo.startswith(b"\x89PNG")
        assert "Total: Rp 50.000" in reply.text
    assert run_command(db_sessionmaker, "/today").photo is None


def test_parse_month_variants():
    from app.services.periods import parse_month

    today = date(2026, 3, 15)
    assert parse_month([], today) == date(2026, 3, 1)
    assert parse_month(["lalu"], today) == parse_month(["bulan", "lalu"], today) == date(2026, 2, 1)
    assert parse_month(["2025-11"], today) == date(2025, 11, 1)
    assert parse_month(["Januari"], today) == date(2026, 1, 1)
    # A month name later than this month means last year's.
    assert parse_month(["okt"], today) == parse_month(["october"], today) == date(2025, 10, 1)
    assert parse_month(["des", "2024"], today) == date(2024, 12, 1)
    assert parse_month(["lalu"], date(2026, 1, 5)) == date(2025, 12, 1)
    assert parse_month(["2025-13"], today) is None
    assert parse_month(["besok"], today) is None


def test_month_for_previous_month(db_sessionmaker):
    today = today_local(SETTINGS.tz)
    last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=10)
    _seed(db_sessionmaker, "Makan", 30000, "food", today)
    _seed(db_sessionmaker, "Bensin", 20000, "transportation", last_month)

    reply = run_command(db_sessionmaker, "/month lalu")
    assert "Bulan ini" not in reply.text
    assert "Total: Rp 20.000" in reply.text and "Transportation" in reply.text
    assert reply.photo is not None

    assert "Bulan ini" in run_command(db_sessionmaker, "/month").text
    assert "Format: /month" in run_command(db_sessionmaker, "/month besok").text
    assert "transaksi" in run_command(db_sessionmaker, f"/month {last_month:%Y-%m}").text


def test_top_lists_most_expensive_items(db_sessionmaker):
    today = today_local(SETTINGS.tz)
    last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=10)
    for name, total in (("Kopi", 18000), ("Sepatu", 450000), ("Bensin", 50000), ("Teh", 5000)):
        _seed(db_sessionmaker, name, total, "shopping", today)
    _seed(db_sessionmaker, "Laptop", 9000000, "electronic", last_month)

    text = run_command(db_sessionmaker, "/top 2").text
    assert text.index("Sepatu") < text.index("Bensin") and "Kopi" not in text and "Laptop" not in text
    assert "1. Sepatu — Rp 450.000" in text

    assert "Laptop" in run_command(db_sessionmaker, "/top lalu").text
    assert "Format: /top" in run_command(db_sessionmaker, "/top besok").text


def test_find_counts_matching_items(db_sessionmaker):
    today = today_local(SETTINGS.tz)
    last_month = (today.replace(day=1) - timedelta(days=1)).replace(day=10)
    _seed(db_sessionmaker, "Kopi Susu", 18000, "food", today)
    _seed(db_sessionmaker, "kopi hitam", 12000, "food", today)
    _seed(db_sessionmaker, "Teh", 5000, "food", today)
    _seed(db_sessionmaker, "Kopi Susu", 20000, "food", last_month)

    text = run_command(db_sessionmaker, "/find KOPI").text
    assert "Dibeli 2 kali, total Rp 30.000" in text and "Teh" not in text

    # Trailing words that read as a period are the period, the rest the keyword.
    assert "Dibeli 1 kali, total Rp 20.000" in run_command(db_sessionmaker, "/find kopi susu bulan lalu").text
    assert "Tidak ada" in run_command(db_sessionmaker, "/find martabak").text
    assert "Format: /find" in run_command(db_sessionmaker, "/find").text
