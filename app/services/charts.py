"""PNG charts for /week and /month, drawn with Pillow.

Rendered on the server so spending data never goes to a third-party chart
service, and Pillow's bundled font avoids shipping a font file.
"""

import io
import math

from PIL import Image, ImageDraw, ImageFont

from app.schemas.expense import Category, category_label
from app.services.formatting import rupiah

# Drawn at SCALE times the final size, then downsampled: Pillow does not
# antialias arcs, and the reduction smooths the donut's edges.
SCALE = 2
WIDTH = 1080
PADDING = 56
HEADER_HEIGHT = 190
DONUT_SIZE = 600
RING_WIDTH = 150
LEGEND_ROW = 76
SWATCH = 30
# Slices smaller than this share get no label on the ring; the legend has it.
MIN_LABELLED_SHARE = 6

BACKGROUND = "#FFFFFF"
TEXT = "#1F2328"
MUTED = "#6B7280"
DIVIDER = "#EEF0F3"

# Fixed per category, so Food is the same colour in every chart.
CATEGORY_COLORS = {
    Category.WORK.value: "#4E79A7",
    Category.HOUSE.value: "#A0CBE8",
    Category.SHOPPING.value: "#E15759",
    Category.TRANSPORTATION.value: "#59A14F",
    Category.FOOD.value: "#F28E2B",
    Category.SNACK.value: "#EDC948",
    Category.VEGETABLE_FRUIT.value: "#8CD17D",
    Category.HEALTH.value: "#FF9DA7",
    Category.ENTERTAINMENT.value: "#B07AA1",
    Category.SUBSCRIPTION.value: "#76B7B2",
    Category.ELECTRONIC.value: "#9C755F",
    Category.DONATION.value: "#D37295",
    Category.OTHER.value: "#BAB0AC",
}
FALLBACK_COLOR = "#BAB0AC"


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.load_default(size=size * SCALE)


def _ink_on(hex_color: str) -> str:
    """Dark or white text, whichever reads better on ``hex_color``."""
    red, green, blue = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    luminance = 0.299 * red + 0.587 * green + 0.114 * blue
    return TEXT if luminance > 160 else "#FFFFFF"


def render_category_chart(title: str, total: int, by_category: list[tuple[str, int]]) -> bytes:
    """A donut of each category's share with the total in the middle, and a
    legend below listing every category's amount and percentage."""
    s = SCALE
    width = WIDTH * s
    pad = PADDING * s
    donut_top = HEADER_HEIGHT * s
    legend_top = donut_top + DONUT_SIZE * s + 48 * s
    height = legend_top + LEGEND_ROW * s * len(by_category) + pad - 16 * s

    image = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.text((pad, pad - 8 * s), title, font=_font(44), fill=TEXT)
    draw.text((pad, pad + 50 * s), f"{len(by_category)} kategori", font=_font(30), fill=MUTED)

    # Slices start at 12 o'clock and run clockwise, largest first.
    size = DONUT_SIZE * s
    left = (width - size) // 2
    box = (left, donut_top, left + size, donut_top + size)
    centre = (left + size / 2, donut_top + size / 2)
    slice_total = sum(amount for _, amount in by_category) or 1
    shares = [round(amount * 100 / total) if total else 0 for _, amount in by_category]

    angle = -90.0
    labels = []
    for (category, amount), share in zip(by_category, shares):
        sweep = 360 * amount / slice_total
        color = CATEGORY_COLORS.get(category, FALLBACK_COLOR)
        draw.pieslice(box, angle, angle + sweep, fill=color)
        if share >= MIN_LABELLED_SHARE:
            labels.append((angle + sweep / 2, f"{share}%", color))
        angle += sweep

    # White spokes between slices, then the hole.
    if len(by_category) > 1:
        angle = -90.0
        for _, amount in by_category:
            radians = math.radians(angle)
            edge = (centre[0] + size / 2 * math.cos(radians), centre[1] + size / 2 * math.sin(radians))
            draw.line((centre, edge), fill=BACKGROUND, width=6 * s)
            angle += 360 * amount / slice_total
    hole = size / 2 - RING_WIDTH * s
    draw.ellipse(
        (centre[0] - hole, centre[1] - hole, centre[0] + hole, centre[1] + hole), fill=BACKGROUND
    )

    ring_middle = size / 2 - RING_WIDTH * s / 2
    for mid_angle, text, color in labels:
        radians = math.radians(mid_angle)
        position = (centre[0] + ring_middle * math.cos(radians), centre[1] + ring_middle * math.sin(radians))
        draw.text(position, text, font=_font(30), fill=_ink_on(color), anchor="mm")

    draw.text((centre[0], centre[1] - 26 * s), "Total", font=_font(30), fill=MUTED, anchor="mm")
    draw.text((centre[0], centre[1] + 22 * s), rupiah(total), font=_font(42), fill=TEXT, anchor="mm")

    # Legend: swatch, name, then amount and share right-aligned.
    row_font = _font(30)
    y = legend_top
    for index, ((category, amount), share) in enumerate(zip(by_category, shares)):
        if index:
            draw.line((pad, y - 14 * s, width - pad, y - 14 * s), fill=DIVIDER, width=2 * s)
        middle = y + 22 * s
        color = CATEGORY_COLORS.get(category, FALLBACK_COLOR)
        draw.rounded_rectangle(
            (pad, middle - SWATCH * s / 2, pad + SWATCH * s, middle + SWATCH * s / 2), radius=8 * s, fill=color
        )
        draw.text((pad + SWATCH * s + 20 * s, middle), category_label(category), font=row_font, fill=TEXT, anchor="lm")
        share_text = f"{share}%" if share or not amount else "<1%"
        draw.text((width - pad, middle), f"{rupiah(amount)}  ·  {share_text}", font=row_font, fill=MUTED, anchor="rm")
        y += LEGEND_ROW * s

    image = image.resize((width // s, height // s), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
