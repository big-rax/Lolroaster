"""Draws the weekly leaderboard as a PNG with Takumi, which lays out HTML and CSS without a browser.

The board is plain data (see Board in leaderboard.py); this module only turns it into an image.
dev/preview_leaderboard.py renders made-up boards with it, to try designs without Discord.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path

import pytakumi
from fontTools.ttLib import TTFont

FONT = Path(__file__).resolve().parent / "assets" / "fonts" / "Fredoka.ttf"  # variable weight, 300 to 700
SCALE = 2  # drawn at 2x so text stays sharp when Discord scales the image
WIDTH = 800  # layout width in CSS pixels
NAME_LIMIT = 18
DETAIL_LIMIT = 28

# Purple-to-red ombre for the title, top to bottom
GRADIENT = ["#7A2BD4", "#9D27BD", "#C22099", "#E01A74", "#FF1020"]
BG = "#341205"
CARD = "#4A1E0D"
CARD_EDGE = "#5E2A14"
TEXT = "#FFF4EE"
MUTED = "#C9A89A"
ACCENT = "#C22099"
MEDALS = ["#F5C542", "#C9D1D9", "#D08A4E"]  # gold, silver, bronze
ON_MEDAL = "#2A1004"

CSS = f"""
.root {{ display: flex; flex-direction: column; width: 100%; background-color: {BG}; padding: 28px 32px;
        font-family: Fredoka; font-weight: 500; color: {TEXT}; }}
.title {{ font-weight: 700; font-size: 46px; line-height: 1.1;
         background-image: linear-gradient(to bottom, {", ".join(GRADIENT)});
         background-clip: text; color: transparent; }}
.subtitle {{ font-size: 15px; color: {MUTED}; margin-top: 4px; margin-bottom: 18px; }}
.card {{ display: flex; flex-direction: column; background-color: {CARD}; border: 1px solid {CARD_EDGE};
        border-radius: 14px; padding: 14px 18px; margin-bottom: 12px; }}
.card-title {{ font-size: 14px; color: {ACCENT}; text-transform: uppercase; letter-spacing: 1.5px;
              margin-bottom: 6px; }}
.row {{ display: flex; align-items: center; height: 38px; }}
.place {{ display: flex; width: 26px; height: 26px; border-radius: 13px; align-items: center;
         justify-content: center; font-size: 14px; margin-right: 12px; }}
.name {{ font-size: 18px; flex-grow: 1; }}
.detail {{ font-size: 14px; color: {MUTED}; margin-right: 12px; }}
.value {{ font-weight: 600; font-size: 21px; }}
.caption {{ font-size: 14px; color: {MUTED}; margin-top: 6px; }}
.footer {{ font-size: 12px; color: {MUTED}; margin-top: 2px; }}
"""


@dataclass
class Row:
    place: int
    name: str
    value: str
    detail: str = ""


@dataclass
class Section:
    title: str
    rows: list[Row]
    caption: str | None = None


@dataclass
class Picture:
    title: str
    subtitle: str
    sections: list[Section]
    footer: list[str]


_renderer: pytakumi.Renderer | None = None
_glyphs: set[int] | None = None


def _get_renderer() -> pytakumi.Renderer:
    global _renderer
    if _renderer is None:
        _renderer = pytakumi.Renderer()
        _renderer.register_font(FONT.read_bytes(), name="Fredoka")
    return _renderer


# Swaps for characters Fredoka doesn't have but text on the board uses
REPLACE = {"→": "to"}


def drawable(text: str) -> str:
    """The text with characters the font can't draw (emoji, most non-Latin scripts) removed."""
    global _glyphs
    if _glyphs is None:
        _glyphs = set(TTFont(FONT).getBestCmap())
    for old, new in REPLACE.items():
        text = text.replace(old, new)
    kept = "".join(ch for ch in text if ord(ch) in _glyphs or ch in "\n ")
    return re.sub(r"\s+", " ", kept).strip()


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def player_name(display_name: str, username: str) -> str:
    """A name the font can draw: the display name, else the username, else a stand-in."""
    for name in (display_name, username):
        name = drawable(name)
        if name:
            return shorten(name, NAME_LIMIT)
    return "Player"


def render(picture: Picture) -> bytes:
    e = lambda text: html.escape(drawable(text))  # noqa: E731
    cards = []
    for section in picture.sections:
        rows = []
        for row in section.rows:
            medal = row.place <= len(MEDALS)
            colors = f"background-color:{MEDALS[row.place - 1]};color:{ON_MEDAL}" if medal else \
                f"background-color:{CARD_EDGE};color:{TEXT}"
            rows.append(
                f'<div class="row"><div class="place" style="{colors}">{row.place}</div>'
                f'<div class="name">{html.escape(row.name)}</div>'
                f'<div class="detail">{e(shorten(row.detail, DETAIL_LIMIT))}</div>'
                f'<div class="value">{e(row.value)}</div></div>'
            )
        caption = f'<div class="caption">{e(section.caption)}</div>' if section.caption else ""
        cards.append(
            f'<div class="card"><div class="card-title">{e(section.title)}</div>{"".join(rows)}{caption}</div>'
        )
    footer = "".join(f'<div class="footer">{e(line)}</div>' for line in picture.footer)
    doc = (
        f'<div class="root"><div class="title">{e(picture.title)}</div>'
        f'<div class="subtitle">{e(picture.subtitle)}</div>{"".join(cards)}{footer}</div>'
    )
    return pytakumi.html_to_pic(
        doc, width=WIDTH * SCALE, device_pixel_ratio=SCALE, css=CSS, renderer=_get_renderer(),
    )
