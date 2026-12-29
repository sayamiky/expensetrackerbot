"""Spending summaries with their chart, and item-level answers (most
expensive items, how often something was bought). Shared by the slash
commands and typed questions such as "bulan lalu habis berapa?"."""

from collections.abc import Callable
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import budget, expense_log
from app.services.charts import render_category_chart
from app.services.formatting import format_item_search, format_summary, format_top_items
from app.services.periods import month_label, month_range, period_range, previous_month
from app.services.replies import BotReply


async def period_summary_reply(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, period: str, today: date
) -> BotReply:
    """"today" or "week"; only the week gets a chart."""
    start, end, label = period_range(period, today)
    async with db_sessionmaker() as session:
        summary = await expense_log.get_period_summary(session, chat_id, start, end)
    return _summary_reply(summary, label, chart=period != "today")


async def month_summary_reply(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, first_day: date, today: date
) -> BotReply:
    """The calendar month starting ``first_day``, with budget progress."""
    start, end = month_range(first_day)
    async with db_sessionmaker() as session:
        summary = await expense_log.get_period_summary(session, chat_id, start, end)
        budgets = await budget.get_budgets(session, chat_id)
    return _summary_reply(summary, month_label(first_day, today), budgets=budgets)


# /top returns at most this many items.
MAX_TOP_ITEMS = 20
DEFAULT_TOP_ITEMS = 5


def analysis_range(summary_period: str | None, summary_month: date | None, today: date) -> tuple[date, date, str]:
    """The period a typed question names; item questions default to this month."""
    if summary_month is not None:
        first_day = summary_month
    elif summary_period == "last_month":
        first_day = previous_month(today)
    elif summary_period in ("today", "week"):
        return period_range(summary_period, today)
    else:
        first_day = today.replace(day=1)
    return month_range(first_day) + (month_label(first_day, today),)


async def top_items_reply(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, start: date, end: date, label: str, limit: int
) -> BotReply:
    limit = min(MAX_TOP_ITEMS, max(1, limit))
    async with db_sessionmaker() as session:
        rows = await expense_log.top_items(session, chat_id, start, end, limit)
    return BotReply(format_top_items(rows, label))


async def item_search_reply(
    db_sessionmaker: Callable[[], AsyncSession], chat_id: int, start: date, end: date, label: str, keyword: str
) -> BotReply:
    # LIKE wildcards in the keyword would match everything; drop them.
    keyword = " ".join(keyword.replace("%", " ").replace("_", " ").split())[:50]
    if not keyword:
        return BotReply("Barang apa yang mau dicari? Contoh: /find kopi")
    async with db_sessionmaker() as session:
        rows = await expense_log.search_items(session, chat_id, start, end, keyword)
    return BotReply(format_item_search(rows, keyword, label))


def _summary_reply(summary, label: str, budgets: dict[str, int] | None = None, chart: bool = True) -> BotReply:
    text = format_summary(summary, label, budgets)
    if not chart or not summary.by_category:
        return BotReply(text)
    return BotReply(text, photo=render_category_chart(label, summary.total, summary.by_category))
