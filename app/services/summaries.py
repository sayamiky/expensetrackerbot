"""Spending summaries with their chart, shared by /today, /week, /month and
typed questions such as "bulan lalu habis berapa?"."""

from collections.abc import Callable
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import budget, expense_log
from app.services.charts import render_category_chart
from app.services.formatting import format_summary
from app.services.periods import month_label, month_range, period_range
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


def _summary_reply(summary, label: str, budgets: dict[str, int] | None = None, chart: bool = True) -> BotReply:
    text = format_summary(summary, label, budgets)
    if not chart or not summary.by_category:
        return BotReply(text)
    return BotReply(text, photo=render_category_chart(label, summary.total, summary.by_category))
