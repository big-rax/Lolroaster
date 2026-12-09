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
         background-image: linear-gradient(180deg, {", ".join(GRADIENT)});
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
    layout: str = "list"  # list: cards stacked, for a full ranking; podium: the compact overview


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


# Discord shows a chat image at most 550x350 (measured in the web app), shrinking anything bigger.
# The podium is drawn at that size, so its text shows at the size it's drawn.
PODIUM_WIDTH = 550
PODIUM_CSS = """
.root { padding: 12px 14px; }
.phead { display: flex; align-items: baseline; margin-bottom: 8px; }
.phead .title { font-size: 26px; margin-right: 10px; }
.phead .subtitle { font-size: 12px; margin: 0; }
.prow { display: flex; flex-direction: row; align-items: center; padding: 5px 10px; margin-bottom: 5px; border-radius: 8px; }
.plabel { font-size: 11px; color: #C22099; text-transform: uppercase; letter-spacing: 0.5px; width: 118px;
          line-height: 1.2; }
.pwho { display: flex; flex-direction: column; flex-grow: 1; }
.pname { font-size: 17px; line-height: 1.2; }
.prest { display: flex; font-size: 12px; color: #C9A89A; line-height: 1.2; }
.prest div { margin-right: 12px; }
.pvalue { font-weight: 600; font-size: 19px; }
.prow .place { width: 22px; height: 22px; border-radius: 11px; font-size: 12px; margin-right: 8px; }
"""


# Compact: each stat's #1 large with #2 and #3 small under it, sized to show 1:1 in Discord's chat.
def _podium(picture: Picture) -> str:
    rows = []
    for section in picture.sections:
        first, rest = section.rows[0], section.rows[1:3]
        others = "".join(f"<div>{r.place}. {html.escape(shorten(r.name, 12))} {_e(r.value)}</div>" for r in rest)
        rest_line = f'<div class="prest">{others}</div>' if others else ""
        rows.append(
            f'<div class="card prow"><div class="plabel">{_e(section.title)}</div>{_place(first)}'
            f'<div class="pwho"><div class="pname">{html.escape(first.name)}</div>{rest_line}</div>'
            f'<div class="pvalue">{_e(first.value)}</div></div>'
        )
    head = f'<div class="phead"><div class="title">{_e(picture.title)}</div>'         f'<div class="subtitle">{_e(picture.subtitle.split(" · ")[0])}</div></div>'
    return f'<div class="root">{head}{"".join(rows)}</div>'


LAYOUTS = {
    "list": (_list, WIDTH, ""), "podium": (_podium, PODIUM_WIDTH, PODIUM_CSS),
}


def render(picture: Picture) -> bytes:
    build, width, css = LAYOUTS[picture.layout]
    return pytakumi.html_to_pic(
        build(picture), width=width * SCALE, device_pixel_ratio=SCALE, css=CSS + css, renderer=_get_renderer(),
    )
