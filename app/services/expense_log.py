"""Database access for receipts: create, confirm, edit, delete, report."""

from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Receipt, ReceiptItem
from app.schemas.expense import Category
from app.services.expense_check import CheckedExpense, allocate

PENDING = "pending"
CONFIRMED = "confirmed"


@dataclass
class PeriodSummary:
    total: int
    count: int
    # Line items across every category; one receipt can hold many.
    item_count: int
    # (category slug, amount), largest first.
    by_category: list[tuple[str, int]]


async def create_receipt(
    session: AsyncSession,
    chat_id: int,
    checked: CheckedExpense,
    *,
    source: str,
    status: str,
    telegram_file_id: str | None = None,
    raw_llm_json: dict | None = None,
    confidence: float | None = None,
    note: str | None = None,
) -> Receipt:
    receipt = Receipt(
        chat_id=chat_id,
        merchant=checked.merchant,
        transaction_date=checked.transaction_date,
        subtotal=checked.subtotal,
        discount=checked.discount,
        tax=checked.tax,
        total=checked.total,
        payment_method=checked.payment_method,
        category=checked.category.value,
        note=note,
        source=source,
        status=status,
        telegram_file_id=telegram_file_id,
        raw_llm_json=raw_llm_json,
        confidence=confidence,
        items=[
            ReceiptItem(
                name=item.name,
                qty=item.qty,
                unit_price=item.unit_price,
                total=item.total,
                net_amount=net,
                category=item.category.value,
            )
            for item, net in zip(checked.items, checked.net_amounts)
        ],
    )
    session.add(receipt)
    await session.commit()
    return receipt


async def get_receipt(session: AsyncSession, chat_id: int, receipt_id: int) -> Receipt | None:
    """A receipt, only if it belongs to ``chat_id`` — never another chat's."""
    result = await session.execute(
        select(Receipt).where(Receipt.id == receipt_id, Receipt.chat_id == chat_id)
    )
    return result.scalar_one_or_none()


async def confirm_receipt(session: AsyncSession, chat_id: int, receipt_id: int) -> Receipt | None:
    """Mark a draft as confirmed. Idempotent: confirming twice is harmless."""
    receipt = await get_receipt(session, chat_id, receipt_id)
    if receipt is None:
        return None
    receipt.status = CONFIRMED
    await session.commit()
    return receipt


async def delete_receipt(session: AsyncSession, chat_id: int, receipt_id: int) -> bool:
    receipt = await get_receipt(session, chat_id, receipt_id)
    if receipt is None:
        return False
    await session.delete(receipt)
    await session.commit()
    return True


async def set_category(
    session: AsyncSession, chat_id: int, receipt_id: int, category: Category
) -> Receipt | None:
    """Move every item of a receipt to one category."""
    receipt = await get_receipt(session, chat_id, receipt_id)
    if receipt is None:
        return None
    for item in receipt.items:
        item.category = category.value
    receipt.category = category.value
    await session.commit()
    return receipt


class ItemEditError(ValueError):
    """An /edit the receipt cannot take; the message is shown to the user."""


async def set_item_total(
    session: AsyncSession, chat_id: int, receipt_id: int, item_number: int, amount: int
) -> Receipt | None:
    """Correct one line's price (1-based ``item_number``); 0 removes the line.

    The receipt's subtotal and total follow the items, with the existing
    discount and tax kept, so a misread line never leaves the totals stale.
    """
    receipt = await get_receipt(session, chat_id, receipt_id)
    if receipt is None:
        return None
    if not 1 <= item_number <= len(receipt.items):
        raise ItemEditError(f"Item nomor {item_number} tidak ada. Struk ini punya {len(receipt.items)} item.")

    item = receipt.items[item_number - 1]
    if amount == 0:
        if len(receipt.items) == 1:
            raise ItemEditError(f"Itu satu-satunya item. Pakai /delete {receipt_id} untuk menghapus transaksinya.")
        receipt.items.remove(item)
    else:
        item.total = amount
        item.unit_price = round(amount / item.qty) if item.qty > 0 else None

    receipt.subtotal = sum(line.total for line in receipt.items)
    receipt.total = max(0, receipt.subtotal - receipt.discount + receipt.tax)
    _reallocate(receipt)
    await session.commit()
    return receipt


# What /edit accepts in place of an item number.
RECEIPT_FIELDS = {
    "pajak": "tax", "tax": "tax",
    "diskon": "discount", "discount": "discount",
    "total": "total",
}


async def set_receipt_amount(
    session: AsyncSession, chat_id: int, receipt_id: int, field: str, amount: int
) -> Receipt | None:
    """Correct the receipt-level tax, discount or total (``field`` as in
    RECEIPT_FIELDS' values); the rest is adjusted so that
    subtotal − discount + tax = total stays true.

    A new total is taken as what was really paid: the gap to the subtotal
    becomes the tax (above it) or the discount (below it).
    """
    receipt = await get_receipt(session, chat_id, receipt_id)
    if receipt is None:
        return None

    subtotal = sum(line.total for line in receipt.items)
    receipt.subtotal = subtotal
    if field == "tax":
        receipt.tax = amount
    elif field == "discount":
        if amount > subtotal + receipt.tax:
            raise ItemEditError(f"Diskon {amount:,} lebih besar dari subtotal + pajak.".replace(",", "."))
        receipt.discount = amount
    else:
        receipt.tax = max(0, amount - subtotal)
        receipt.discount = max(0, subtotal - amount)
    receipt.total = subtotal - receipt.discount + receipt.tax
    _reallocate(receipt)
    await session.commit()
    return receipt


def _reallocate(receipt: Receipt) -> None:
    """Spread the receipt total over its items (net_amount) and refresh the
    dominant category, as create_receipt does for a fresh receipt."""
    shares = allocate([line.total for line in receipt.items], receipt.total)
    by_category: dict[str, int] = {}
    for line, share in zip(receipt.items, shares):
        line.net_amount = share
        by_category[line.category] = by_category.get(line.category, 0) + share
    receipt.category = max(by_category, key=lambda category: by_category[category])


async def list_receipts_for_day(session: AsyncSession, chat_id: int, day: date) -> list[Receipt]:
    """Confirmed receipts dated ``day``, oldest first."""
    result = await session.execute(
        select(Receipt)
        .where(Receipt.chat_id == chat_id, Receipt.status == CONFIRMED, Receipt.transaction_date == day)
        .order_by(Receipt.created_at, Receipt.id)
    )
    return list(result.scalars())


async def get_period_summary(
    session: AsyncSession, chat_id: int, start: date, end: date
) -> PeriodSummary:
    """Confirmed spending between ``start`` and ``end`` (inclusive)."""
    in_period = (
        Receipt.chat_id == chat_id,
        Receipt.status == CONFIRMED,
        Receipt.transaction_date >= start,
        Receipt.transaction_date <= end,
    )
    totals = await session.execute(
        select(func.coalesce(func.sum(Receipt.total), 0), func.count(Receipt.id)).where(*in_period)
    )
    total, count = totals.one()

    # Categories are summed per item (net of receipt discount/tax), since one
    # supermarket receipt can span several categories.
    by_category = await session.execute(
        select(ReceiptItem.category, func.sum(ReceiptItem.net_amount), func.count(ReceiptItem.id))
        .join(Receipt, Receipt.id == ReceiptItem.receipt_id)
        .where(*in_period)
        .group_by(ReceiptItem.category)
        .order_by(func.sum(ReceiptItem.net_amount).desc())
    )
    rows = by_category.all()
    return PeriodSummary(
        total=int(total),
        count=int(count),
        item_count=sum(int(items) for _, _, items in rows),
        by_category=[(category, int(amount)) for category, amount, _ in rows],
    )


async def get_day_total(session: AsyncSession, chat_id: int, day: date) -> int:
    return (await get_period_summary(session, chat_id, day, day)).total


async def list_receipts_between(
    session: AsyncSession, chat_id: int, start: date, end: date
) -> list[Receipt]:
    """Confirmed receipts in a date range, for /export."""
    result = await session.execute(
        select(Receipt)
        .where(
            Receipt.chat_id == chat_id,
            Receipt.status == CONFIRMED,
            Receipt.transaction_date >= start,
            Receipt.transaction_date <= end,
        )
        .order_by(Receipt.transaction_date, Receipt.id)
    )
    return list(result.scalars())



def _item_rows(chat_id: int, start: date, end: date):
    """Confirmed line items in a date range, each with its receipt."""
    return (
        select(ReceiptItem, Receipt)
        .join(Receipt, Receipt.id == ReceiptItem.receipt_id)
        .where(
            Receipt.chat_id == chat_id,
            Receipt.status == CONFIRMED,
            Receipt.transaction_date >= start,
            Receipt.transaction_date <= end,
        )
    )


async def top_items(
    session: AsyncSession, chat_id: int, start: date, end: date, limit: int
) -> list[tuple[ReceiptItem, Receipt]]:
    """The most expensive lines by printed price, highest first."""
    result = await session.execute(
        _item_rows(chat_id, start, end).order_by(ReceiptItem.total.desc(), ReceiptItem.id).limit(limit)
    )
    return list(result.tuples())


async def search_items(
    session: AsyncSession, chat_id: int, start: date, end: date, keyword: str
) -> list[tuple[ReceiptItem, Receipt]]:
    """Lines whose item or merchant name contains ``keyword`` (any case),
    newest first. The merchant counts so "indomaret" finds every line
    bought there."""
    pattern = f"%{keyword}%"
    result = await session.execute(
        _item_rows(chat_id, start, end)
        .where(ReceiptItem.name.ilike(pattern) | Receipt.merchant.ilike(pattern))
        .order_by(Receipt.transaction_date.desc(), ReceiptItem.id)
    )
    return list(result.tuples())
