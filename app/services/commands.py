"""Slash commands. These bypass the LLM entirely: parsing and validation
happen here, against whatever the user typed after the command name."""

import csv
import io
import re
from collections.abc import Callable
from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.schemas.expense import CATEGORY_LABELS, category_label, parse_category
from app.services import budget, error_log, expense_log
from app.services.callbacks import render_receipt
from app.services.formatting import format_history, rupiah, to_local
from app.services.periods import MONTHS_ID, month_range, parse_month, parse_period, today_local
from app.services.replies import BotReply
from app.services.summaries import (
    DEFAULT_TOP_ITEMS,
    item_search_reply,
    month_summary_reply,
    period_summary_reply,
    top_items_reply,
)

# Registered with Telegram's setMyCommands (scripts/set_webhook.py), so they
# show up in the "/" menu.
BOT_COMMANDS: list[tuple[str, str]] = [
    ("history", "Semua transaksi hari ini"),
    ("today", "Total hari ini per kategori"),
    ("week", "Total 7 hari terakhir per kategori"),
    ("month", "Total per kategori bulan ini; /month lalu atau /month 2026-10"),
    ("top", "Barang termahal: /top 5 oktober"),
    ("find", "Cari barang: /find kopi bulan lalu"),
    ("categories", "Daftar kategori"),
    ("category", "Ubah kategori: /category <id> <kategori>"),
    ("edit", "Ubah harga item/pajak/diskon/total: /edit <id> <no|pajak|diskon|total> <nominal>"),
    ("delete", "Hapus transaksi: /delete <id>"),
    ("budget", "Lihat/set budget: /budget <kategori> <nominal>"),
    ("export", "CSV transaksi: /export, /export lalu, /export oktober"),
    ("help", "Cara pakai bot"),
]

HELP_TEXT = (
    "💸 Bot pencatat pengeluaran\n\n"
    "Cara mencatat:\n"
    "• Kirim foto struk belanja → cek draft → tekan ✅ Simpan\n"
    "• Atau tulis saja, misalnya: makan siang 25rb, bensin 50k kemarin\n\n"
    "Perintah:\n"
    "/history — semua transaksi hari ini\n"
    "/history yesterday atau /history 2026-11-01 — tanggal lain\n"
    "/today, /week, /month — ringkasan per kategori\n"
    "/month lalu, /month oktober, /month 2026-10 — bulan lain\n"
    "/top [jumlah] [periode] — barang termahal, contoh: /top 5 oktober\n"
    "/find <barang> [periode] — berapa kali & berapa total, contoh: /find kopi bulan lalu\n"
    "   periode: kosong = bulan ini, minggu, lalu, nama bulan, atau 2026-10\n"
    "/categories — daftar kategori\n"
    "/category <id> <kategori> — ubah kategori, contoh: /category 42 food\n"
    "/edit <id> <no item> <harga> — ubah harga item, contoh: /edit 42 2 15000 (0 = hapus item)\n"
    "/edit <id> pajak|diskon|total <nominal> — ubah pajak, diskon, atau total\n"
    "/delete <id> — hapus transaksi, contoh: /delete 42\n"
    "/budget — lihat budget bulan ini\n"
    "/budget <kategori> <nominal> — set budget, contoh: /budget food 2jt (0 = hapus)\n"
    "/export — CSV transaksi bulan ini; /export lalu, /export oktober, /export 2026-10 untuk bulan lain\n"
    "/logs — error terakhir (buat debug)"
)

HISTORY_USAGE = "Format: /history [yesterday | YYYY-MM-DD]\nContoh: /history 2026-11-01"
CATEGORY_USAGE = "Format: /category <id> <kategori>\nContoh: /category 42 food\nLihat /categories untuk daftar kategori."
EDIT_USAGE = (
    "Format:\n"
    "/edit <id> <no item> <harga> — harga item (0 = hapus item)\n"
    "/edit <id> pajak <nominal> — pajak/biaya layanan\n"
    "/edit <id> diskon <nominal> — diskon\n"
    "/edit <id> total <nominal> — total yang dibayar\n\n"
    "Contoh: /edit 42 2 15rb, /edit 42 pajak 29760, /edit 42 total 215.760\n"
    "Angka lain menyesuaikan otomatis. Kalau total diubah, selisihnya dari "
    "subtotal dicatat sebagai pajak (lebih) atau diskon (kurang)."
)
DELETE_USAGE = "Format: /delete <id>\nContoh: /delete 42\nNomor id ada di /history."
BUDGET_USAGE = "Format: /budget <kategori> <nominal>\nContoh: /budget food 2000000 atau /budget food 2jt\nNominal 0 menghapus budget."
MONTH_FORMATS = "lalu | nama bulan [tahun] | YYYY-MM"
MONTH_USAGE = f"Format: /month [{MONTH_FORMATS}]\nContoh: /month lalu, /month oktober, /month okt 2025, /month 2026-10"
TOP_USAGE = (
    "Format: /top [jumlah] [periode]\n"
    "Contoh: /top, /top 10, /top 5 oktober, /top 3 minggu, /top lalu\n"
    "Periode: kosong = bulan ini, minggu = 7 hari terakhir, lalu, nama bulan, atau 2026-10."
)
FIND_USAGE = (
    "Format: /find <barang> [periode]\n"
    "Contoh: /find kopi, /find bensin bulan lalu, /find indomaret oktober\n"
    "Mencari di nama item dan nama toko. Periode kosong = bulan ini."
)
EXPORT_USAGE = f"Format: /export [{MONTH_FORMATS}]\nContoh: /export lalu, /export 2026-10"

_AMOUNT_RE = re.compile(r"^(\d+(?:[.,]\d+)*)(rb|ribu|k|jt|juta)?$")
_MULTIPLIERS = {"rb": 1_000, "ribu": 1_000, "k": 1_000, "jt": 1_000_000, "juta": 1_000_000}


def parse_command(text: str) -> tuple[str, list[str]]:
    """Split "/cmd@BotName arg1 arg2" into ("/cmd", ["arg1", "arg2"])."""
    parts = text.strip().split()
    command = parts[0].split("@")[0].lower()
    return command, parts[1:]


def parse_amount(raw: str) -> int | None:
    """"2000000", "2.000.000", "2jt", "1,5jt", "500rb", "Rp50k" -> rupiah."""
    cleaned = raw.strip().lower().replace("rp", "").replace(" ", "")
    match = _AMOUNT_RE.match(cleaned)
    if not match:
        return None
    number, suffix = match.groups()
    if suffix:
        # With a suffix, a single separator is a decimal point: "1,5jt".
        try:
            value = float(number.replace(",", "."))
        except ValueError:
            return None
        return round(value * _MULTIPLIERS[suffix])
    return int(number.replace(".", "").replace(",", ""))


async def handle_command(
    db_sessionmaker: Callable[[], AsyncSession], settings: Settings, chat_id: int, text: str
) -> BotReply:
    """Route a "/..." message to its handler; unknown commands get the help text."""
    command, args = parse_command(text)
    today = today_local(settings.tz)

    if command in ("/start", "/help"):
        return BotReply(HELP_TEXT)
    if command == "/history":
        return await _handle_history(db_sessionmaker, settings, chat_id, args, today)
    if command in ("/today", "/week"):
        return await period_summary_reply(db_sessionmaker, chat_id, command[1:], today)
    if command == "/month":
        first_day = parse_month(args, today)
        if first_day is None:
            return BotReply(MONTH_USAGE)
        return await month_summary_reply(db_sessionmaker, chat_id, first_day, today)
    if command == "/top":
        return await _handle_top(db_sessionmaker, chat_id, args, today)
    if command == "/find":
        return await _handle_find(db_sessionmaker, chat_id, args, today)
    if command == "/categories":
        return BotReply(_categories_text())
    if command == "/category":
        return await _handle_category(db_sessionmaker, chat_id, args)
    if command == "/edit":
        return await _handle_edit(db_sessionmaker, settings, chat_id, args, today)
    if command == "/delete":
        return await _handle_delete(db_sessionmaker, chat_id, args)
    if command == "/budget":
        return await _handle_budget(db_sessionmaker, chat_id, args, today)
    if command == "/export":
        return await _handle_export(db_sessionmaker, chat_id, args, today)
    if command == "/logs":
        return await _handle_logs(db_sessionmaker, settings)
    return BotReply("Perintah tidak dikenal.\n\n" + HELP_TEXT)


async def _handle_history(
    db_sessionmaker: Callable[[], AsyncSession], settings: Settings, chat_id: int, args: list[str], today: date
) -> BotReply:
    if not args:
        day = today
    elif len(args) == 1 and args[0].lower() in ("yesterday", "kemarin"):
        day = today - timedelta(days=1)
    elif len(args) == 1:
        try:
            day = date.fromisoformat(args[0])
        except ValueError:
            return BotReply(HISTORY_USAGE)
    else:
        return BotReply(HISTORY_USAGE)

    async with db_sessionmaker() as session:
        receipts = await expense_log.list_receipts_for_day(session, chat_id, day)
    return BotReply(format_history(receipts, day, settings.tz))


async def _handle_top(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, args: list[str], today: date
) -> BotReply:
    limit = DEFAULT_TOP_ITEMS
    if args and args[0].isdigit():
        limit, args = int(args[0]), args[1:]
    period = parse_period(args, today)
    if period is None:
        return BotReply(TOP_USAGE)
    return await top_items_reply(db_sessionmaker, chat_id, *period, limit)


async def _handle_find(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, args: list[str], today: date
) -> BotReply:
    """The trailing words are the period when they read as one ("oktober",
    "bulan lalu", "okt 2025"); everything before them is the keyword."""
    if not args:
        return BotReply(FIND_USAGE)
    for split in (len(args) - 2, len(args) - 1):
        if split >= 1 and (period := parse_period(args[split:], today)) is not None:
            keyword_words = args[:split]
            break
    else:
        period, keyword_words = parse_period([], today), args
    return await item_search_reply(db_sessionmaker, chat_id, *period, " ".join(keyword_words))


def _categories_text() -> str:
    lines = ["Daftar kategori (pakai nama di kiri untuk perintah):"]
    lines.extend(f"• {category.value} — {label}" for category, label in CATEGORY_LABELS.items())
    return "\n".join(lines)


async def _handle_category(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, args: list[str]
) -> BotReply:
    if len(args) < 2 or not args[0].lstrip("#").isdigit():
        return BotReply(CATEGORY_USAGE)
    category = parse_category(" ".join(args[1:]))
    if category is None:
        return BotReply("Kategori tidak dikenal.\n\n" + _categories_text())

    async with db_sessionmaker() as session:
        receipt = await expense_log.set_category(session, chat_id, int(args[0].lstrip("#")), category)
    if receipt is None:
        return BotReply("Transaksi tidak ditemukan. Cek nomornya di /history.")
    return BotReply(f"Kategori transaksi #{receipt.id} diubah ke {category_label(category.value)}.")


async def _handle_edit(
    db_sessionmaker: Callable[[], AsyncSession], settings: Settings, chat_id: int, args: list[str], today: date
) -> BotReply:
    target = args[1].lower() if len(args) == 3 else ""
    if not args or not args[0].lstrip("#").isdigit() or not (target.isdigit() or target in expense_log.RECEIPT_FIELDS):
        return BotReply(EDIT_USAGE)
    amount = parse_amount(args[2])
    if amount is None:
        return BotReply("Harga tidak dikenali.\n\n" + EDIT_USAGE)

    async with db_sessionmaker() as session:
        try:
            receipt_id = int(args[0].lstrip("#"))
            if target.isdigit():
                receipt = await expense_log.set_item_total(session, chat_id, receipt_id, int(target), amount)
            else:
                receipt = await expense_log.set_receipt_amount(
                    session, chat_id, receipt_id, expense_log.RECEIPT_FIELDS[target], amount
                )
        except expense_log.ItemEditError as exc:
            return BotReply(str(exc))
        if receipt is None:
            return BotReply("Transaksi tidak ditemukan. Cek nomornya di /history.")
        text, markup = await render_receipt(session, settings, receipt, today)
    return BotReply("✏️ Diperbarui.\n\n" + text, reply_markup=markup)


async def _handle_delete(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, args: list[str]
) -> BotReply:
    if len(args) != 1 or not args[0].lstrip("#").isdigit():
        return BotReply(DELETE_USAGE)
    receipt_id = int(args[0].lstrip("#"))
    async with db_sessionmaker() as session:
        deleted = await expense_log.delete_receipt(session, chat_id, receipt_id)
    if not deleted:
        return BotReply("Transaksi tidak ditemukan. Cek nomornya di /history.")
    return BotReply(f"🗑️ Transaksi #{receipt_id} dihapus.")


async def _handle_budget(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, args: list[str], today: date
) -> BotReply:
    if not args:
        start, end = month_range(today)
        async with db_sessionmaker() as session:
            budgets = await budget.get_budgets(session, chat_id)
            summary = await expense_log.get_period_summary(session, chat_id, start, end)
        if not budgets:
            return BotReply("Belum ada budget.\n\n" + BUDGET_USAGE)
        spent = dict(summary.by_category)
        lines = [f"💰 Budget {MONTHS_ID[today.month - 1]} {today.year}:"]
        for category, limit in sorted(budgets.items()):
            amount = spent.get(category, 0)
            lines.append(
                f"• {category_label(category)}: {rupiah(amount)} / {rupiah(limit)} ({amount * 100 // limit}%)"
            )
        return BotReply("\n".join(lines))

    if len(args) != 2:
        return BotReply(BUDGET_USAGE)
    category = parse_category(args[0])
    amount = parse_amount(args[1])
    if category is None:
        return BotReply("Kategori tidak dikenal.\n\n" + _categories_text())
    if amount is None:
        return BotReply("Nominal tidak valid.\n\n" + BUDGET_USAGE)

    async with db_sessionmaker() as session:
        await budget.set_budget(session, chat_id, category, amount)
    label = category_label(category.value)
    if amount == 0:
        return BotReply(f"Budget {label} dihapus.")
    return BotReply(f"Budget {label} diset {rupiah(amount)} per bulan.")


async def _handle_export(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, args: list[str], today: date
) -> BotReply:
    month_day = parse_month(args, today)
    if month_day is None:
        return BotReply(EXPORT_USAGE)

    start, end = month_range(month_day)
    async with db_sessionmaker() as session:
        receipts = await expense_log.list_receipts_between(session, chat_id, start, end)

    month_label = f"{MONTHS_ID[start.month - 1]} {start.year}"
    if not receipts:
        return BotReply(f"Belum ada transaksi di {month_label}.")

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        ["date", "receipt_id", "merchant", "item", "qty", "unit_price", "item_total",
         "net_amount", "category", "payment_method", "source"]
    )
    for receipt in receipts:
        for item in receipt.items:
            writer.writerow([
                receipt.transaction_date.isoformat(), receipt.id, receipt.merchant or "", item.name,
                f"{item.qty:g}", item.unit_price if item.unit_price is not None else "", item.total,
                item.net_amount, item.category, receipt.payment_method or "", receipt.source,
            ])

    total = sum(receipt.total for receipt in receipts)
    # utf-8-sig so Excel opens item names with accents/emoji correctly.
    content = buffer.getvalue().encode("utf-8-sig")
    return BotReply(
        f"📎 Export {month_label}: {len(receipts)} transaksi, total {rupiah(total)}.",
        document=(f"expenses-{start:%Y-%m}.csv", content),
    )


async def _handle_logs(db_sessionmaker: Callable[[], AsyncSession], settings: Settings) -> BotReply:
    async with db_sessionmaker() as session:
        errors = await error_log.get_recent_errors(session, limit=5)

    if not errors:
        return BotReply("Belum ada error yang tercatat.")

    lines = ["5 error terakhir:"]
    for entry in errors:
        local_time = to_local(entry.created_at, settings.tz)
        lines.append(
            f"- [{local_time:%d/%m %H:%M} WITA] {entry.error_type} (chat {entry.chat_id}): {entry.message}"
        )
    return BotReply("\n".join(lines))
