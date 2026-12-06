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
# The overview is drawn wide: Discord shrinks tall images to fit the chat, which made it tiny
WIDE_WIDTH = 1180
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
.who {{ display: flex; flex-direction: column; flex-grow: 1; }}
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
    layout: str = "list"  # list: cards stacked, for a full ranking; bands: one wide row per stat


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


def _e(text: str) -> str:
    return html.escape(drawable(text))


def _place(row: Row) -> str:
    medal = row.place <= len(MEDALS)
    colors = f"background-color:{MEDALS[row.place - 1]};color:{ON_MEDAL}" if medal else \
        f"background-color:{CARD_EDGE};color:{TEXT}"
    return f'<div class="place" style="{colors}">{row.place}</div>'


def _footer(picture: Picture) -> str:
    return "".join(f'<div class="footer">{_e(line)}</div>' for line in picture.footer)


def _header(picture: Picture) -> str:
    return f'<div class="title">{_e(picture.title)}</div><div class="subtitle">{_e(picture.subtitle)}</div>'


# Cards stacked top to bottom, one row per player. Used for a stat's full ranking.
def _list(picture: Picture) -> str:
    cards = []
    for section in picture.sections:
        rows = [
            f'<div class="row">{_place(row)}<div class="name">{html.escape(row.name)}</div>'
            f'<div class="detail">{_e(shorten(row.detail, DETAIL_LIMIT))}</div>'
            f'<div class="value">{_e(row.value)}</div></div>'
            for row in section.rows
        ]
        caption = f'<div class="caption">{_e(section.caption)}</div>' if section.caption else ""
        cards.append(
            f'<div class="card"><div class="card-title">{_e(section.title)}</div>{"".join(rows)}{caption}</div>'
        )
    return f'<div class="root">{_header(picture)}{"".join(cards)}{_footer(picture)}</div>'


BANDS_CSS = """
.band { display: flex; flex-direction: row; align-items: center; padding: 12px 18px; margin-bottom: 10px; }
.label { display: flex; flex-direction: column; width: 270px; margin-right: 18px; }
.label .caption { margin-top: 4px; font-size: 13px; }
.chips { display: flex; flex-grow: 1; gap: 12px; }
.chip { display: flex; align-items: center; width: 33%; }
.bname { font-size: 18px; line-height: 1.15; }
.bline { display: flex; align-items: baseline; }
.bvalue { font-weight: 600; font-size: 20px; margin-right: 8px; }
.bdetail { font-size: 13px; color: #C9A89A; }
"""


# One wide row per stat: its name and caption on the left, the top 3 side by side.
def _bands(picture: Picture) -> str:
    bands = []
    for section in picture.sections:
        chips = []
        for row in section.rows:
            detail = f'<div class="bdetail">{_e(shorten(row.detail, 20))}</div>' if row.detail else ""
            chips.append(
                f'<div class="chip">{_place(row)}<div class="who"><div class="bname">{html.escape(row.name)}</div>'
                f'<div class="bline"><div class="bvalue">{_e(row.value)}</div>{detail}</div></div></div>'
            )
        caption = f'<div class="caption">{_e(section.caption)}</div>' if section.caption else ""
        bands.append(
            f'<div class="card band"><div class="label"><div class="card-title">{_e(section.title)}</div>'
            f'{caption}</div><div class="chips">{"".join(chips)}</div></div>'
        )
    return f'<div class="root">{_header(picture)}{"".join(bands)}{_footer(picture)}</div>'


LAYOUTS = {"list": (_list, WIDTH, ""), "bands": (_bands, WIDE_WIDTH, BANDS_CSS)}


def render(picture: Picture) -> bytes:
    build, width, css = LAYOUTS[picture.layout]
    return pytakumi.html_to_pic(
        build(picture), width=width * SCALE, device_pixel_ratio=SCALE, css=CSS + css, renderer=_get_renderer(),
    )
