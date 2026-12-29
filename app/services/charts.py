"""PNG charts for /week and /month, drawn with Pillow.

Rendered on the server so spending data never goes to a third-party chart
service, and Pillow's bundled font avoids shipping a font file.
"""

import io

from PIL import Image, ImageDraw, ImageFont

from app.schemas.expense import category_label
from app.services.formatting import rupiah

WIDTH = 1080
PADDING = 56
ROW_HEIGHT = 92
BAR_HEIGHT = 20

BACKGROUND = "#FFFFFF"
TEXT = "#1F2328"
MUTED = "#6B7280"
TRACK = "#EEF0F3"
BAR = "#2F6FEB"


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.load_default(size=size)


def render_category_chart(title: str, total: int, by_category: list[tuple[str, int]]) -> bytes:
    """One horizontal bar per category, largest first, each with its amount
    and share of ``total``. Bars are scaled to the largest category so small
    ones stay visible."""
    title_font, subtitle_font, row_font = _font(44), _font(32), _font(30)
    header_height = 200
    height = header_height + ROW_HEIGHT * len(by_category) + PADDING - 24

    image = Image.new("RGB", (WIDTH, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.text((PADDING, PADDING - 8), title, font=title_font, fill=TEXT)
    draw.text((PADDING, PADDING + 50), f"Total {rupiah(total)}", font=subtitle_font, fill=MUTED)

    largest = max((amount for _, amount in by_category), default=0) or 1
    bar_width = WIDTH - 2 * PADDING
    y = header_height
    for category, amount in by_category:
        share = round(amount * 100 / total) if total else 0
        value = f"{rupiah(amount)}  ·  {share}%"
        draw.text((PADDING, y), category_label(category), font=row_font, fill=TEXT)
        draw.text((WIDTH - PADDING, y), value, font=row_font, fill=MUTED, anchor="ra")

        bar_top = y + 44
        draw.rounded_rectangle(
            (PADDING, bar_top, PADDING + bar_width, bar_top + BAR_HEIGHT), radius=BAR_HEIGHT // 2, fill=TRACK
        )
        filled = max(BAR_HEIGHT, round(bar_width * amount / largest))
        draw.rounded_rectangle(
            (PADDING, bar_top, PADDING + filled, bar_top + BAR_HEIGHT), radius=BAR_HEIGHT // 2, fill=BAR
        )
        y += ROW_HEIGHT

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
