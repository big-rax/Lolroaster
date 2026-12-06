"""Renders the leaderboard images with made-up players, through the bot's own code, so the design can be
changed and checked without Discord or the database.

    python dev/preview_leaderboard.py

Writes dev/previews/<board>_<page>.png and prints how long each render took.
"""
import sys
import time
import types
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from bot import leaderboard as lb, leaderboard_image  # noqa: E402
from bot.leaderboard import PlayerWeek  # noqa: E402

OUT = Path(__file__).resolve().parent / "previews"
TZ = ZoneInfo("America/Los_Angeles")
MONDAY = date(2026, 11, 30)


def player(hours, games, launches, longest, night):
    return PlayerWeek(
        played=timedelta(hours=hours),
        by_game={g: timedelta(hours=h) for g, h in games.items()},
        launches=launches,
        longest=timedelta(hours=longest),
        longest_game=max(games, key=games.get),
        night=timedelta(hours=night),
    )


# (display name, username). Covers a long name, one with emoji, and one the font can't draw at all.
MEMBERS = {
    "1": ("Bob", "bob"), "2": ("Al 🎮", "al"), "3": ("xX_TheMidnightGrinder_Xx", "grinder"), "4": ("Kong", "kong"),
    "5": ("sleepy", "sleepy"), "6": ("Мира", "mira_"),
}
THIS = {
    "1": player(14.2, {"Deadlock": 11.0, "Hades II": 3.2}, 6, 4.5, 2.5),
    "2": player(9.0, {"Hades II": 9.0}, 11, 1.6, 0.0),
    "3": player(22.7, {"Deadlock": 15.0, "Balatro": 7.7}, 9, 6.1, 8.3),
    "4": player(5.4, {"Balatro": 5.4}, 3, 2.0, 0.4),
    "5": player(0.6, {"Warhammer 40,000: Space Marine 2": 0.6}, 1, 0.6, 0.0),
    "6": player(12.0, {"Deadlock": 12.0}, 14, 3.0, 1.2),
}
LAST = {"1": player(16.0, {"Deadlock": 16.0}, 5, 3.0, 1.0), "3": player(8.0, {"Deadlock": 8.0}, 4, 2.0, 2.0),
        "6": player(2.0, {"Deadlock": 2.0}, 3, 1.0, 0.0)}
AI_CAPTIONS = {
    "hours": "22.7 hours in one week means the Deadlock servers should start charging xX rent.",
    "launches": "Mira opened Deadlock 14 times, which is less a gaming habit and more a nervous tic.",
}

# Stand-ins for Discord and the database
guild = types.SimpleNamespace(
    id=1, name="Preview",
    get_member=lambda uid: types.SimpleNamespace(display_name=MEMBERS[str(uid)][0], name=MEMBERS[str(uid)][1]),
)
lb.week_stats = lambda g, monday, ids=None: (THIS, LAST, TZ)
lb.get_leaderboard_captions = lambda g, monday: AI_CAPTIONS
written = datetime(2026, 12, 2, 21, 0, tzinfo=timezone.utc)
lb.get_sofar_captions = lambda g, monday: (AI_CAPTIONS, {"hours": "3", "launches": "6"}, written)


def main():
    OUT.mkdir(exist_ok=True)
    for name, so_far in (("weekly", False), ("sofar", True)):
        for page in range(len(lb.build_board(guild, MONDAY, so_far).pages)):
            board = lb.build_board(guild, MONDAY, so_far, page)
            picture = lb.board_picture(guild, board)
            leaderboard_image.render(picture)  # warm up, as a running bot would be
            start = time.perf_counter()
            png = leaderboard_image.render(picture)
            ms = (time.perf_counter() - start) * 1000
            path = OUT / f"{name}_{page}.png"
            path.write_bytes(png)
            print(f"{path.name:<14} {ms:5.1f} ms  {len(png) / 1024:4.0f} KB  {board.pages[page][2:].strip()}")


if __name__ == "__main__":
    main()
