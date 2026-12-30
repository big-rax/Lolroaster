from __future__ import annotations

import asyncio
import io
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, available_timezones

import discord
from discord import app_commands

from .activities import tracked_games
from .events import find_announce_channel
from . import leaderboard_image, roaster
from .store import (
    get_guild_settings, get_leaderboard_captions, get_opted_in_ids, get_recording_start, get_sessions_between,
    get_roast_history, get_sofar_captions, is_user_opted_in, save_leaderboard_captions, save_roast,
    save_sofar_captions, set_leaderboard_enabled, set_leaderboard_last_week, set_leaderboard_tz,
)

DEFAULT_TZ = "America/Los_Angeles"
CHECK_EVERY = 5 * 60  # seconds between checks for servers whose week just ended
# Relaunching a game within this long (crash, restart, the bot reconnecting) counts as the same session
MERGE_GAP = timedelta(minutes=10)
NIGHT_HOURS = (0, 6)  # local hours that count as late night: midnight to 6am
TOP_N = 3
# Tracked, but left off the board for now. League is WIP until there's a Riot API key that doesn't expire.
WIP_GAMES = {"league of legends"}
# Tracked activities that aren't games, so they don't count as time played
NOT_GAMES = {"neovim"}

# A roast for whoever tops each category. One is picked at random.
CAPTIONS = {
    "hours": ["Go outside.", "The chair has a permanent imprint now.", "This is a full-time job at this point."],
    "launches": ["Can't commit to anything, not even a game.", "Alt-F4 speedrun."],
    "longest": ["Hydrate. Please.", "Did they even get up?"],
    "night": ["Sleep is for the weak, apparently.", "Work tomorrow? Never heard of it."],
    "jump": ["Whatever happened this week, are you ok?", "Relapse of the week."],
}
MEDALS = ["🥇", "🥈", "🥉"]
OVERVIEW_TITLE = "🏆 Overview (top 3)"

Interval = tuple[datetime, datetime]


@dataclass
class PlayerWeek:
    played: timedelta = timedelta(0)
    by_game: dict[str, timedelta] = field(default_factory=dict)
    launches: int = 0
    longest: timedelta = timedelta(0)
    longest_game: str | None = None
    night: timedelta = timedelta(0)


def _merge(intervals: list[Interval], gap: timedelta = timedelta(0)) -> list[Interval]:
    merged: list[Interval] = []
    for start, end in sorted(intervals):
        if merged and start - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


# How much of the interval falls inside [start, end).
def _overlap(interval: Interval, start: datetime, end: datetime) -> timedelta:
    return max(timedelta(0), min(interval[1], end) - max(interval[0], start))


# How much of the interval falls in late-night hours, local to tz.
def _night_overlap(interval: Interval, tz: ZoneInfo) -> timedelta:
    total = timedelta(0)
    day = interval[0].astimezone(tz).date()
    while day <= interval[1].astimezone(tz).date():
        total += _overlap(interval, _local_midnight(day, tz, NIGHT_HOURS[0]), _local_midnight(day, tz, NIGHT_HOURS[1]))
        day += timedelta(days=1)
    return total


# Works out each player's stats for [start, end) from (discord_id, game_name, started_at, ended_at) rows.
# Sessions still going (ended_at None) count up to now.
def summarize(rows: list[tuple], start: datetime, end: datetime, tz: ZoneInfo, now: datetime) -> dict[str, PlayerWeek]:
    sessions: dict[str, dict[str, list[Interval]]] = {}
    names: dict[str, str] = {}
    for discord_id, game, started, ended in rows:
        sessions.setdefault(discord_id, {}).setdefault(game.lower(), []).append((started, ended or now))
        names[game.lower()] = game

    players = {}
    for discord_id, games in sessions.items():
        player = PlayerWeek()
        for key, intervals in games.items():
            played = sum((_overlap(i, start, end) for i in _merge(intervals)), timedelta(0))
            if played:
                player.by_game[names[key]] = played
            for session in _merge(intervals, MERGE_GAP):
                if start <= session[0] < end:
                    player.launches += 1
                length = _overlap(session, start, end)
                if length > player.longest:
                    player.longest, player.longest_game = length, names[key]
        # Two games open at once only counts once toward total and late-night time
        for interval in _merge([i for intervals in games.values() for i in intervals]):
            player.played += _overlap(interval, start, end)
            clipped = (max(interval[0], start), min(interval[1], end))
            if clipped[0] < clipped[1]:
                player.night += _night_overlap(clipped, tz)
        if player.played:
            players[discord_id] = player
    return players


# "24m" under an hour, "4.9h" from there up
def _hours(t: timedelta) -> str:
    minutes = round(t.total_seconds() / 60)
    if minutes < 60:
        return f"{minutes}m"
    return f"{t.total_seconds() / 3600:.1f}h"


# A stat the board ranks: key (for captions), title, each player's value, and how a value is shown.
@dataclass
class Category:
    key: str
    title: str
    value: Callable[[str], Any]
    text: Callable[[str, Any], str]
    zero: Any = 0


# The stats the board ranks. last is the week before, or None if recording didn't cover it.
def categories(this: dict[str, PlayerWeek], last: dict[str, PlayerWeek] | None) -> list[Category]:
    stats = [
        Category(
            "hours", "⏱️ Most hours played", lambda uid: this[uid].played,
            lambda uid, v: f"**{_hours(v)}** (mostly {max(this[uid].by_game, key=this[uid].by_game.get)})",
            timedelta(0),
        ),
        Category(
            "launches", "🚀 Most launches", lambda uid: this[uid].launches,
            lambda uid, v: f"**{v}** {'time' if v == 1 else 'times'} launched",
        ),
        Category(
            "longest", "🪑 Longest session", lambda uid: this[uid].longest,
            lambda uid, v: f"**{_hours(v)}** of {this[uid].longest_game}" if v else "**0m**",
            timedelta(0),
        ),
        Category(
            "night", "🌙 Night owl (12am to 6am)", lambda uid: this[uid].night,
            lambda uid, v: f"**{_hours(v)}**", timedelta(0),
        ),
    ]
    if last is not None:
        def change(uid):
            return this[uid].played - (last[uid].played if uid in last else timedelta(0))
        stats.append(Category(
            "jump", "📈 Biggest jump from last week", change,
            lambda uid, v: f"**{'+' if v >= timedelta(0) else '-'}{_hours(abs(v))}** "
                           f"({_hours(this[uid].played - v)} → {_hours(this[uid].played)})",
            timedelta(0),
        ))
    return stats


# Every player who played this week, best first, as [(discord_id, text)]. With top_only, just the top
# few who scored above zero (a drop from last week doesn't earn a spot on the overview).
def ranking(this: dict[str, PlayerWeek], category: Category, top_only: bool = False) -> list[tuple[str, str]]:
    ranked = sorted(this, key=category.value, reverse=True)
    if top_only:
        ranked = [uid for uid in ranked if category.value(uid) > category.zero][:TOP_N]
    return [(uid, category.text(uid, category.value(uid))) for uid in ranked]


def _place(i: int) -> str:
    return MEDALS[i] if i < len(MEDALS) else f"`{i + 1}.`"


def server_tz(settings: dict) -> ZoneInfo:
    return ZoneInfo(settings["leaderboard_tz"] or DEFAULT_TZ)


# Monday of the week that contains `when`, in the server's timezone.
def week_monday(when: datetime, tz: ZoneInfo) -> date:
    local = when.astimezone(tz).date()
    return local - timedelta(days=local.weekday())


def _local_midnight(day: date, tz: ZoneInfo, hour: int = 0) -> datetime:
    # In UTC, since Python subtracts two times in the same zone by clock time, which ignores DST changes
    return datetime.combine(day, time(hour), tz).astimezone(timezone.utc)


def _week_bounds(monday: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    return _local_midnight(monday, tz), _local_midnight(monday + timedelta(days=7), tz)


# Games that count on this server's board: what it tracks, minus WIP games and non-games.
def _counted_games(guild_id: int) -> set[str]:
    return set(tracked_games(guild_id)) - WIP_GAMES - NOT_GAMES


# Opted-in members' stats for the week starting on `monday` and the week before, plus the server's
# timezone. Last week is None if the bot wasn't recording for all of it. member_ids narrows it down.
def week_stats(
    guild: discord.Guild, monday: date, member_ids: set[str] | None = None
) -> tuple[dict[str, PlayerWeek], dict[str, PlayerWeek] | None, ZoneInfo]:
    tz = server_tz(get_guild_settings(str(guild.id)))
    start, end = _week_bounds(monday, tz)
    last_start, _ = _week_bounds(monday - timedelta(days=7), tz)
    opted_in = get_opted_in_ids()
    members = [str(m.id) for m in guild.members if not m.bot and str(m.id) in opted_in]
    if member_ids is not None:
        members = [m for m in members if m in member_ids]
    games = _counted_games(guild.id)
    rows = [r for r in get_sessions_between(members, last_start, end) if r[1].lower() in games]

    now = datetime.now(timezone.utc)
    this = summarize(rows, start, end, tz, now)
    recording_start = get_recording_start()
    covered = recording_start is not None and recording_start <= last_start
    last = summarize(rows, last_start, start, tz, now) if covered else None
    return this, last, tz


def _display_name(guild: discord.Guild, uid: str) -> str:
    member = guild.get_member(int(uid))
    return member.display_name if member else "someone"


@dataclass
class BoardSection:
    category: Category
    entries: list[tuple[str, str]]  # (discord_id, text) best first
    caption: str | None = None


# One page of the leaderboard, as data. It's drawn as an image (leaderboard_image.py), or as an embed
# if drawing fails.
@dataclass
class Board:
    monday: date
    so_far: bool
    page: int
    pages: list[str]  # every page's title, for the dropdown
    tz: ZoneInfo
    sections: list[BoardSection]
    captions_note: str | None = None


# Page 0 is the overview (top 3 of every stat), then each stat gets a page ranking everyone who played.
# Returns the board for the week starting on `monday`, or None if no opted-in member played anything.
# A page past the end shows the last page, since stats nobody scored in are left out.
def build_board(guild: discord.Guild, monday: date, so_far: bool = False, page: int = 0) -> Board | None:
    this, last, tz = week_stats(guild, monday)
    if not this:
        return None
    stats = [c for c in categories(this, last) if ranking(this, c, top_only=True)]
    pages = [OVERVIEW_TITLE] + [c.title for c in stats]
    page = max(0, min(page, len(pages) - 1))
    board = Board(monday, so_far, page, pages, tz, [])
    if page > 0:
        category = stats[page - 1]
        board.sections.append(BoardSection(category, ranking(this, category)))
        return board

    if so_far:
        ai_captions, caption_leaders, written_at = get_sofar_captions(str(guild.id), monday)
    else:
        ai_captions, caption_leaders, written_at = get_leaderboard_captions(str(guild.id), monday), {}, None
    for category in stats:
        entries = ranking(this, category, top_only=True)
        caption = None
        if so_far:
            # Only AI captions here, and only while the player they roast is still #1
            if category.key in ai_captions and caption_leaders.get(category.key) == entries[0][0]:
                caption = ai_captions[category.key]
        else:
            # AI-written when the post got them, otherwise canned. Canned ones are seeded by week
            # so the caption stays the same when flipping back to this page.
            caption = ai_captions.get(category.key) or random.Random(f"{monday}{category.key}").choice(
                CAPTIONS[category.key]
            )
        board.sections.append(BoardSection(category, entries, caption))
    if so_far and written_at is not None and any(s.caption for s in board.sections):
        local = written_at.astimezone(tz)
        clock = local.strftime("%I:%M %p").lstrip("0")
        board.captions_note = f"Captions from {local:%a} {clock}. They refresh daily, and when a #1 changes"
    return board


FOOTER = "Only opted-in players are ranked. League of Legends is WIP and not counted yet"


def _dates(board: Board) -> str:
    sunday = board.monday + timedelta(days=6)
    return f"{board.monday:%b} {board.monday.day} to {sunday:%b} {sunday.day}"


def _board_title(board: Board) -> str:
    return "This week so far" if board.so_far else "Weekly leaderboard"


# The fallback look: the embed the board was before it became an image.
def board_embed(board: Board) -> discord.Embed:
    dates = f"{_dates(board)} ({board.tz.key} time)"
    title = f"📊 {_board_title(board)}"
    if board.page == 0:
        embed = discord.Embed(title=title, description=dates, color=discord.Color.gold())
        for section in board.sections:
            lines = [f"{_place(i)} <@{uid}> {text}" for i, (uid, text) in enumerate(section.entries)]
            if section.caption:
                lines.append(f"-# {section.caption}")
            embed.add_field(name=section.category.title, value="\n".join(lines), inline=False)
    else:
        # The description fits far more than a field, so a whole server's ranking goes there
        section = board.sections[0]
        lines = [f"{_place(i)} <@{uid}> {text}" for i, (uid, text) in enumerate(section.entries)]
        embed = discord.Embed(
            title=f"{title}: {section.category.title}", description=f"{dates}\n\n" + "\n".join(lines),
            color=discord.Color.gold(),
        )
    footer = FOOTER.replace("League", "🚧 League")
    if board.captions_note:
        footer += f"\n{board.captions_note}"
    embed.set_footer(text=footer)
    return embed


# "**14.2h** (mostly Deadlock)" -> ("14.2h", "mostly Deadlock")
def _value_detail(text: str) -> tuple[str, str]:
    value, _, detail = text.removeprefix("**").partition("**")
    detail = detail.strip()
    if detail.startswith("(") and detail.endswith(")"):
        detail = detail[1:-1]
    return value, detail


def board_picture(guild: discord.Guild, board: Board) -> leaderboard_image.Picture:
    def name(uid: str) -> str:
        member = guild.get_member(int(uid))
        return leaderboard_image.player_name(member.display_name, member.name) if member else "Someone"

    def rows(entries):
        return [leaderboard_image.Row(i + 1, name(uid), *_value_detail(text)) for i, (uid, text) in enumerate(entries)]

    def plain(title: str) -> str:
        return title.split(" ", 1)[1]  # drop the emoji; the image font doesn't draw them

    subtitle = f"{_dates(board)} · {board.tz.key.replace('_', ' ')} time"
    if board.page == 0:
        title = _board_title(board)
        sections = [leaderboard_image.Section(plain(s.category.title), rows(s.entries), s.caption)
                    for s in board.sections]
        layout = "podium"
    else:
        section = board.sections[0]
        title = plain(section.category.title)
        subtitle = f"{_board_title(board)} · {subtitle}"
        sections = [leaderboard_image.Section("Everyone who played", rows(section.entries))]
        layout = "list"
    footer = [f"{FOOTER}."] + ([f"{board.captions_note}."] if board.captions_note else [])
    return leaderboard_image.Picture(title, subtitle, sections, footer, layout)


# The overview image is sized to show full size in Discord, which leaves no room for captions, so
# they go in the message text above it. None for the stat pages.
def board_text(board: Board) -> str | None:
    if board.page != 0:
        return None
    lines = [f"**{s.category.title}:** {s.caption}" for s in board.sections if s.caption]
    if board.captions_note:
        lines.append(f"-# {board.captions_note}")
    return "\n".join(lines) or None


# What to send for a board: the image, or the embed if drawing it failed. Pass to send() or edit_message().
# content=None clears the text when the dropdown moves from the overview to a stat page.
def board_message(guild: discord.Guild, board: Board) -> dict[str, Any]:
    view = leaderboard_view(board.monday, board.so_far, board.page, board.pages)
    try:
        png = leaderboard_image.render(board_picture(guild, board))
    except Exception as e:
        print(f"Leaderboard image failed in {guild.name}, sending the embed instead: {e!r}", flush=True)
        return {"content": None, "embed": board_embed(board), "attachments": [], "view": view}
    file = discord.File(io.BytesIO(png), filename=f"leaderboard-{board.monday:%Y%m%d}-{board.page}.png")
    return {"content": board_text(board), "embed": None, "attachments": [file], "view": view}


# send() takes files= rather than attachments=, and no embed=None
def _for_send(message: dict[str, Any]) -> dict[str, Any]:
    message = dict(message)
    message["files"] = message.pop("attachments")
    for key in ("embed", "content"):
        if message[key] is None:
            del message[key]
    return message


# A dropdown of the leaderboard's pages, named after what each shows. The week and mode live in the
# custom_id, so dropdowns on old posts keep working after a restart; main.py registers this with
# client.add_dynamic_items().
class LeaderboardPageSelect(
    discord.ui.DynamicItem[discord.ui.Select],
    template=r"lolroaster:lbpage:(?P<monday>\d{8}):(?P<mode>[tw])",
):
    def __init__(self, monday: date, so_far: bool, pages: list[str] = (), current: int = 0):
        options = []
        for i, title in enumerate(pages):
            emoji, label = title.split(" ", 1)  # titles start with their emoji, e.g. "⏱️ Most hours played"
            options.append(discord.SelectOption(label=label, value=str(i), emoji=emoji, default=i == current))
        super().__init__(discord.ui.Select(
            placeholder="Jump to a stat...", options=options or [discord.SelectOption(label="Overview", value="0")],
            custom_id=f"lolroaster:lbpage:{monday:%Y%m%d}:{'t' if so_far else 'w'}",
        ))
        self.monday, self.so_far = monday, so_far

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Select, match
    ) -> LeaderboardPageSelect:
        # The options don't matter here: the callback reads the pick and sends a fresh dropdown
        return cls(datetime.strptime(match["monday"], "%Y%m%d").date(), match["mode"] == "t")

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            return
        page = int(interaction.data["values"][0])
        board = build_board(interaction.guild, self.monday, self.so_far, page)
        if board is None:
            await interaction.response.send_message("There's nothing on this leaderboard anymore.", ephemeral=True)
            return
        await interaction.response.edit_message(**board_message(interaction.guild, board))


def leaderboard_view(monday: date, so_far: bool, page: int, pages: list[str]) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(LeaderboardPageSelect(monday, so_far, pages, page))
    return view


# Has the AI write the overview captions for a finished week and saves them. Any failure leaves the
# canned captions in place.
async def _write_captions(guild: discord.Guild, monday: date, so_far: bool = False) -> None:
    if not roaster.enabled():
        return
    this, last, _ = week_stats(guild, monday)
    if not this:
        return
    stats = {}
    for category in categories(this, last):
        top = ranking(this, category, top_only=True)
        if top:
            # The embed's text uses Discord markdown; the model gets it plain
            stats[category.key] = {
                "title": category.title.split(" ", 1)[1],
                "top": [f"{_display_name(guild, uid)}: {text.replace('**', '')}" for uid, text in top],
            }
    captions = await roaster.leaderboard_captions(stats, so_far)
    if not captions:
        return
    if so_far:
        save_sofar_captions(str(guild.id), monday, captions, _leaders(this, last))
    else:
        save_leaderboard_captions(str(guild.id), monday, captions)
    which = "so-far " if so_far else ""
    print(f"AI {which}captions written for {guild.name}: {len(captions)} of {len(stats)}", flush=True)


# The #1 player's Discord ID in each stat that has one
def _leaders(this: dict[str, PlayerWeek], last: dict[str, PlayerWeek] | None) -> dict[str, str]:
    leaders = {}
    for category in categories(this, last):
        top = ranking(this, category, top_only=True)
        if top:
            leaders[category.key] = top[0][0]
    return leaders


# So-far captions are rewritten when they're from an earlier day, or when a #1 has changed and they're at
# least this old. In between, a caption whose #1 got overtaken is hidden (see build_board).
SOFAR_REFRESH_GAP = timedelta(hours=3)
# After a failed AI call, wait this long before trying again, so an outage doesn't mean a call per view
SOFAR_RETRY_GAP = timedelta(minutes=10)
# One lock per server, so two people opening the so-far board at once don't both call the AI
_sofar_locks: dict[int, asyncio.Lock] = {}
_sofar_attempts: dict[int, datetime] = {}


def _sofar_due(
    captions: dict[str, str], saved_leaders: dict[str, str], written_at: datetime | None,
    leaders: dict[str, str], tz: ZoneInfo, now: datetime,
) -> bool:
    if not captions or written_at is None:
        return True
    if written_at.astimezone(tz).date() != now.astimezone(tz).date():
        return True  # a new day
    return saved_leaders != leaders and now - written_at >= SOFAR_REFRESH_GAP


# Writes or refreshes this week's so-far captions if they're due. Otherwise the saved ones are reused.
async def _ensure_sofar_captions(guild: discord.Guild, monday: date) -> None:
    if not roaster.enabled():
        return
    async with _sofar_locks.setdefault(guild.id, asyncio.Lock()):
        now = datetime.now(timezone.utc)
        attempted = _sofar_attempts.get(guild.id)
        if attempted is not None and now - attempted < SOFAR_RETRY_GAP:
            return
        this, last, tz = week_stats(guild, monday)
        if not this:
            return
        captions, saved_leaders, written_at = get_sofar_captions(str(guild.id), monday)
        if not _sofar_due(captions, saved_leaders, written_at, _leaders(this, last), tz, now):
            return
        _sofar_attempts[guild.id] = now
        await _write_captions(guild, monday, so_far=True)
        if get_sofar_captions(str(guild.id), monday)[2] != written_at:
            _sofar_attempts.pop(guild.id, None)  # it worked, so no wait before the next refresh


# When each server's next week starts. Kept in memory so the loop can skip the database until then;
# querying it every few minutes would keep Neon from ever scaling to zero.
_next_check: dict[int, datetime] = {}


# Posts last week's leaderboard once the server's week has rolled over to Monday.
async def _post_if_due(guild: discord.Guild) -> None:
    now = datetime.now(timezone.utc)
    if guild.id in _next_check and now < _next_check[guild.id]:
        return
    settings = get_guild_settings(str(guild.id))
    tz = server_tz(settings)
    current = week_monday(now, tz)
    next_week = _local_midnight(current + timedelta(days=7), tz)
    last_done = settings["leaderboard_last_week"]
    if not settings["leaderboard_enabled"] or (last_done is not None and last_done >= current):
        _next_check[guild.id] = next_week
        return
    # Marked before posting so a failing post isn't retried every few minutes
    set_leaderboard_last_week(str(guild.id), current)
    _next_check[guild.id] = next_week
    if last_done is None:
        return  # first check for this server: its first board is posted when the week in progress ends

    finished = current - timedelta(days=7)
    await _write_captions(guild, finished)
    board = build_board(guild, finished)
    if board is None:
        print(f"Weekly leaderboard in {guild.name}: skipped, nobody played", flush=True)
        return
    channel = find_announce_channel(guild)
    if channel is None:
        print(f"Weekly leaderboard in {guild.name}: skipped, no channel to post in", flush=True)
        return
    try:
        await channel.send(**_for_send(board_message(guild, board)))
        print(f"Weekly leaderboard posted in {guild.name}", flush=True)
    except (discord.Forbidden, discord.HTTPException) as e:
        print(f"Couldn't post weekly leaderboard in {guild.name}: {e}", flush=True)


async def leaderboard_loop(client: discord.Client) -> None:
    await client.wait_until_ready()
    while True:
        for guild in client.guilds:
            try:
                await _post_if_due(guild)
            except Exception as e:
                print(f"Weekly leaderboard check failed in {guild.name}: {e!r}", flush=True)
        await asyncio.sleep(CHECK_EVERY)


# /roast leaderboard show, toggle and timezone.
def register_leaderboard(roast: app_commands.Group) -> None:
    leaderboard = app_commands.Group(name="leaderboard", description="Weekly playtime leaderboard", parent=roast)

    async def _guild_or_reply(interaction: discord.Interaction, admin: bool = False) -> bool:
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server I've been added to.", ephemeral=True)
            return False
        if admin and not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("You need the Manage Server permission to change this.", ephemeral=True)
            return False
        return True

    @leaderboard.command(name="show", description="Show this week's standings so far, or last week's results")
    @app_commands.choices(week=[
        app_commands.Choice(name="This week so far", value="this"),
        app_commands.Choice(name="Last week", value="last"),
    ])
    async def show(interaction: discord.Interaction, week: str = "this") -> None:
        if not await _guild_or_reply(interaction):
            return
        await interaction.response.defer()
        settings = get_guild_settings(str(interaction.guild_id))
        monday = week_monday(datetime.now(timezone.utc), server_tz(settings))
        if week == "last":
            monday -= timedelta(days=7)  # reuses the Monday post's captions; no AI call
        else:
            await _ensure_sofar_captions(interaction.guild, monday)
        board = build_board(interaction.guild, monday, so_far=week == "this")
        if board is None:
            await interaction.followup.send("Nobody opted in has played anything that counts yet. Suspicious.")
            return
        await interaction.followup.send(**_for_send(board_message(interaction.guild, board)))

    @leaderboard.command(name="toggle", description="(Admin) Turn the weekly leaderboard post on or off")
    async def toggle(interaction: discord.Interaction) -> None:
        if not await _guild_or_reply(interaction, admin=True):
            return
        enabled = not get_guild_settings(str(interaction.guild_id))["leaderboard_enabled"]
        set_leaderboard_enabled(str(interaction.guild_id), enabled)
        _next_check.pop(interaction.guild_id, None)  # recheck with the new setting
        if enabled:
            await interaction.response.send_message(
                "The weekly leaderboard is on. It's posted Monday at midnight in the game ping channel."
            )
        else:
            await interaction.response.send_message("The weekly leaderboard won't be posted anymore.")

    @leaderboard.command(name="timezone", description="(Admin) Set the timezone the leaderboard's weeks follow")
    @app_commands.describe(timezone="e.g. America/New_York. Leave empty to go back to America/Los_Angeles")
    async def set_timezone(interaction: discord.Interaction, timezone: str | None = None) -> None:
        if not await _guild_or_reply(interaction, admin=True):
            return
        if timezone is not None and timezone not in available_timezones():
            await interaction.response.send_message(
                f"`{timezone}` isn't a timezone I know. Pick one from the suggestions.", ephemeral=True
            )
            return
        set_leaderboard_tz(str(interaction.guild_id), timezone)
        _next_check.pop(interaction.guild_id, None)  # the week now starts at a different time
        await interaction.response.send_message(
            f"Leaderboard weeks now run Monday to Sunday in {timezone or DEFAULT_TZ} time."
        )

    @set_timezone.autocomplete("timezone")
    async def timezone_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        query = current.strip().lower().replace(" ", "_")
        matches = sorted(
            (tz for tz in available_timezones() if query in tz.lower() and "/" in tz),
            key=lambda tz: (not tz.lower().startswith(query), tz),
        )
        return [app_commands.Choice(name=tz, value=tz) for tz in matches[:25]]


ROAST_ME_COOLDOWN = timedelta(minutes=10)
# Used when there's no AI key, the budget's gone, or the model call fails
CANNED_ROASTS = [
    "{hours} this week. Your chair filed a complaint.",
    "{hours} of gaming and somehow nothing to show for it.",
    "{hours} this week. Imagine putting that into literally anything else.",
]
NOTHING_PLAYED = [
    "Nothing played this week. Either you touched grass or you're hiding something.",
    "Zero hours tracked. Suspiciously clean record.",
]
_roast_me_used: dict[int, datetime] = {}
# Voices for /roast me. Seven, a prime, so cycling voices and focuses together takes a long time to repeat.
VOICES = [
    "a sports commentator calling the play-by-play",
    "a disappointed parent",
    "a nature documentary narrator",
    "an overly supportive hype man who roasts them by accident",
    "a dramatic movie trailer narrator",
    "a deadpan customer service rep",
    "a fortune teller reading their future",
]
RECENT_PER_SERVER = 5
# Each server's last few roasts, so people with similar stats don't get the same jokes. Resets on restart.
_recent_roasts: dict[int, deque[str]] = {}


# What a roast can focus on, limited to stats this player actually has
def _roast_focuses(player: PlayerWeek, last: dict[str, PlayerWeek] | None) -> list[str]:
    focuses = ["their total hours", "the game they play most", "how many times they launched games"]
    if player.longest_game:
        focuses.append("their longest session")
    if player.night:
        focuses.append("their late-night gaming")
    if last is not None:
        focuses.append("how this week compares to last week")
    return focuses


# The focus and voice for someone's nth roast. Steps through both lists, starting at a different point
# for each person, so nobody gets the same angle twice in a row and two people rarely line up.
def _roast_angle(uid: str, uses: int, focuses: list[str]) -> tuple[str, str]:
    offset = int(uid) % 97
    return focuses[(offset + uses) % len(focuses)], VOICES[(offset * 3 + uses) % len(VOICES)]


# This week's stats for one player as plain lines for the roast prompt, or [] if they haven't played.
def _roast_stats(this: PlayerWeek | None, last: dict[str, PlayerWeek] | None, uid: str) -> list[str]:
    if this is None:
        return []
    top_games = sorted(this.by_game.items(), key=lambda g: g[1], reverse=True)[:3]
    lines = [
        f"Played {_hours(this.played)} so far this week",
        "Most played: " + ", ".join(f"{game} ({_hours(t)})" for game, t in top_games),
        f"Launched a game {this.launches} times",
    ]
    if this.longest_game:
        lines.append(f"Longest session: {_hours(this.longest)} of {this.longest_game}")
    if this.night:
        lines.append(f"Played {_hours(this.night)} between midnight and 6am")
    if last is not None:
        lines.append(f"Last week: {_hours(last[uid].played) if uid in last else '0m'}")
    return lines


def register_roast_me(roast: app_commands.Group) -> None:
    @roast.command(name="me", description="Get roasted for your gaming this week")
    async def roast_me(interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("This command only works in a server I've been added to.", ephemeral=True)
            return
        uid = str(interaction.user.id)
        if not is_user_opted_in(uid):
            await interaction.response.send_message("You're not opted in. Run `/roast toggle` first.", ephemeral=True)
            return
        now = datetime.now(timezone.utc)
        used = _roast_me_used.get(interaction.user.id)
        if used is not None and now - used < ROAST_ME_COOLDOWN:
            wait = ROAST_ME_COOLDOWN - (now - used)
            await interaction.response.send_message(
                f"Still recovering from the last one. Try again in {_hours(wait)}.", ephemeral=True
            )
            return
        _roast_me_used[interaction.user.id] = now
        await interaction.response.defer()

        monday = week_monday(now, server_tz(get_guild_settings(str(interaction.guild_id))))
        this, last, _ = week_stats(interaction.guild, monday, {uid})
        stats = _roast_stats(this.get(uid), last, uid)
        recent = _recent_roasts.setdefault(interaction.guild.id, deque(maxlen=RECENT_PER_SERVER))
        if not stats:
            line = random.choice(NOTHING_PLAYED)
        else:
            uses, last_roast = get_roast_history(uid)
            focus, voice = _roast_angle(uid, uses, _roast_focuses(this[uid], last))
            avoid = list(recent) + ([last_roast] if last_roast and last_roast not in recent else [])
            line = await roaster.roast_player(interaction.user.display_name, stats, focus, voice, avoid)
            if line is None:
                line = random.choice(CANNED_ROASTS).format(hours=_hours(this[uid].played))
            else:
                recent.append(line)
                save_roast(uid, line)
        await interaction.followup.send(
            f"{interaction.user.mention} {line}", allowed_mentions=discord.AllowedMentions.none()
        )
