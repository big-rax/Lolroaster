from __future__ import annotations
from datetime import date, datetime
import os
import psycopg
from . import config  # noqa: F401  (loads .env so DATABASE_URL is set)

DATABASE_URL = os.getenv("DATABASE_URL")

_conn: psycopg.Connection | None = None

# Returns a shared autocommit connection to Neon, reconnecting if it was dropped
# (Neon scales idle computes to zero, which closes open connections).
def _get_conn() -> psycopg.Connection:
    global _conn
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set. Run `neon link` or add it to .env.")
    if _conn is None or _conn.closed or _conn.broken:
        # prepare_threshold=None disables server-side prepared statements, which the
        # pooled (PgBouncer) endpoint doesn't need.
        _conn = psycopg.connect(DATABASE_URL, autocommit=True, prepare_threshold=None)
    return _conn

# Runs a query, retrying once on a fresh connection if the old one went stale.
def _execute(query: str, params: tuple = ()) -> psycopg.Cursor:
    try:
        return _get_conn().execute(query, params)
    except psycopg.OperationalError:
        global _conn
        _conn = None
        return _get_conn().execute(query, params)

# Creates the three DB tables if they don't already exist: riot_links (linked accounts),
# allowed_channels (channels the bot can operate in), and opted_in_users (opt-in list).
def init_db() -> None:
    _execute("""
        CREATE TABLE IF NOT EXISTS riot_links (
            discord_id TEXT PRIMARY KEY,
            puuid TEXT NOT NULL,
            game_name TEXT NOT NULL,
            tag_line TEXT NOT NULL
        )
    """)
    _execute("""
        CREATE TABLE IF NOT EXISTS allowed_channels (
            channel_id TEXT PRIMARY KEY,
            guild_id TEXT NOT NULL
        )
    """)
    _execute("""
        CREATE TABLE IF NOT EXISTS opted_in_users (
            discord_id TEXT PRIMARY KEY
        )
    """)
    # Users who want game pings to @mention them. Everyone else is named without a notification.
    _execute("""
        CREATE TABLE IF NOT EXISTS ping_mention_users (
            discord_id TEXT PRIMARY KEY
        )
    """)
    # Per-server bot switch. mode is 'all' (every channel) or 'specific' (allowed_channels only).
    # Servers without a row behave as enabled + 'specific', matching the original behavior.
    _execute("""
        CREATE TABLE IF NOT EXISTS guild_settings (
            guild_id TEXT PRIMARY KEY,
            enabled BOOLEAN NOT NULL DEFAULT TRUE,
            mode TEXT NOT NULL DEFAULT 'specific' CHECK (mode IN ('all', 'specific'))
        )
    """)
    # Where game pings go (/roast game channel). NULL means the default: the first allowed channel.
    _execute("ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS ping_channel_id TEXT")
    # Weekly leaderboard: whether it's posted, the timezone its Monday-Sunday weeks follow (NULL means the
    # default), and the Monday of the last week it was posted for, so restarts don't post twice.
    _execute("ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS leaderboard_enabled BOOLEAN NOT NULL DEFAULT TRUE")
    _execute("ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS leaderboard_tz TEXT")
    _execute("ALTER TABLE guild_settings ADD COLUMN IF NOT EXISTS leaderboard_last_week DATE")
    # Extra activities a server added with /roast game, on top of the built-in defaults.
    # message is the text after the mention; NULL means use the generic message.
    _execute("""
        CREATE TABLE IF NOT EXISTS tracked_games (
            guild_id TEXT NOT NULL,
            game_name TEXT NOT NULL,
            message TEXT,
            added_by TEXT NOT NULL
        )
    """)
    _execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS tracked_games_guild_name
        ON tracked_games (guild_id, lower(game_name))
    """)
    _execute("""
        CREATE TABLE IF NOT EXISTS steam_links (
            discord_id TEXT PRIMARY KEY,
            steam_id TEXT NOT NULL
        )
    """)
    # Play sessions recorded from Discord presence. ended_at is NULL while the session is open;
    # last_seen is refreshed periodically so sessions left open by a crash can be closed sensibly.
    _execute("""
        CREATE TABLE IF NOT EXISTS game_sessions (
            id BIGSERIAL PRIMARY KEY,
            discord_id TEXT NOT NULL,
            game_name TEXT NOT NULL,
            started_at TIMESTAMPTZ NOT NULL,
            ended_at TIMESTAMPTZ,
            last_seen TIMESTAMPTZ NOT NULL
        )
    """)
    _execute("""
        CREATE INDEX IF NOT EXISTS game_sessions_user_game
        ON game_sessions (discord_id, lower(game_name), started_at)
    """)
    # AI roasts: what each model cost per calendar month (UTC), for the monthly budget cap
    _execute("""
        CREATE TABLE IF NOT EXISTS ai_usage (
            month DATE NOT NULL,
            model TEXT NOT NULL,
            calls INTEGER NOT NULL DEFAULT 0,
            cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
            PRIMARY KEY (month, model)
        )
    """)
    # /roast me: how many times each person has used it (picks the next angle) and their last roast
    # (so the next one doesn't repeat it). One row per person, overwritten each time.
    _execute("""
        CREATE TABLE IF NOT EXISTS roast_me_history (
            discord_id TEXT PRIMARY KEY,
            uses INTEGER NOT NULL DEFAULT 0,
            last_roast TEXT
        )
    """)
    # AI captions written for a posted weekly leaderboard, so page flips and later views show the same ones
    _execute("""
        CREATE TABLE IF NOT EXISTS leaderboard_captions (
            guild_id TEXT NOT NULL,
            week_start DATE NOT NULL,
            category TEXT NOT NULL,
            caption TEXT NOT NULL,
            PRIMARY KEY (guild_id, week_start, category)
        )
    """)
    # AI captions for a server's "this week so far" board, with the #1 player each one was written about.
    # Rewritten when the day changes or a #1 changes (see leaderboard.py). Only the latest set is kept.
    _execute("""
        CREATE TABLE IF NOT EXISTS leaderboard_sofar_captions (
            guild_id TEXT NOT NULL,
            week_start DATE NOT NULL,
            category TEXT NOT NULL,
            caption TEXT NOT NULL,
            leader TEXT NOT NULL,
            written_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (guild_id, week_start, category)
        )
    """)

# Saves a server's bot settings. mode is ignored by the bot while enabled is False.
def set_guild_settings(guild_id: str, enabled: bool, mode: str = "specific") -> None:
    _execute("""
        INSERT INTO guild_settings (guild_id, enabled, mode)
        VALUES (%s, %s, %s)
        ON CONFLICT (guild_id) DO UPDATE SET
            enabled = excluded.enabled,
            mode = excluded.mode
    """, (guild_id, enabled, mode))

# Returns a server's settings as {"enabled": bool, "mode": str, "ping_channel_id": str | None,
# "leaderboard_enabled": bool, "leaderboard_tz": str | None, "leaderboard_last_week": date | None},
# with defaults if none are saved.
def get_guild_settings(guild_id: str) -> dict:
    row = _execute("""
        SELECT enabled, mode, ping_channel_id, leaderboard_enabled, leaderboard_tz, leaderboard_last_week
        FROM guild_settings WHERE guild_id = %s
    """, (guild_id,)).fetchone()
    if row:
        return {
            "enabled": row[0], "mode": row[1], "ping_channel_id": row[2],
            "leaderboard_enabled": row[3], "leaderboard_tz": row[4], "leaderboard_last_week": row[5],
        }
    return {
        "enabled": True, "mode": "specific", "ping_channel_id": None,
        "leaderboard_enabled": True, "leaderboard_tz": None, "leaderboard_last_week": None,
    }

# Sets (or with None, clears) the channel game pings are posted in. Leaves the other settings alone.
def set_ping_channel(guild_id: str, channel_id: str | None) -> None:
    _execute("""
        INSERT INTO guild_settings (guild_id, ping_channel_id) VALUES (%s, %s)
        ON CONFLICT (guild_id) DO UPDATE SET ping_channel_id = excluded.ping_channel_id
    """, (guild_id, channel_id))

# Replaces a server's allowed channel list with exactly the given channels.
def set_allowed_channels(guild_id: str, channel_ids: list[str]) -> None:
    with _get_conn().transaction():
        _execute("DELETE FROM allowed_channels WHERE guild_id = %s", (guild_id,))
        for channel_id in channel_ids:
            _execute("""
                INSERT INTO allowed_channels (channel_id, guild_id)
                VALUES (%s, %s)
                ON CONFLICT (channel_id) DO UPDATE SET guild_id = excluded.guild_id
            """, (channel_id, guild_id))

# Returns True if the bot should interact in this channel, based on the server's settings:
# off -> never, 'all' -> always, 'specific' (or no settings saved) -> only allowed channels.
def is_bot_active(guild_id: str | None, channel_id: str) -> bool:
    if guild_id is None:
        return False  # DMs
    row = _execute("""
        SELECT g.enabled, g.mode,
               EXISTS (SELECT 1 FROM allowed_channels WHERE channel_id = %s)
        FROM (SELECT %s::text AS guild_id) q
        LEFT JOIN guild_settings g USING (guild_id)
    """, (channel_id, guild_id)).fetchone()
    enabled, mode, channel_allowed = row
    if enabled is False:
        return False
    if mode == "all":
        return True
    return channel_allowed

# Returns a list of all allowed channel IDs for a given server (guild).
def get_allowed_channels(guild_id: str) -> list:
    rows = _execute(
        "SELECT channel_id FROM allowed_channels WHERE guild_id = %s", (guild_id,)
    ).fetchall()
    return [row[0] for row in rows]

# Saves a Discord user's linked Riot account. If the user already has a link, it overwrites it.
def save_link(discord_id: str, puuid: str, game_name: str, tag_line: str) -> None:
    _execute("""
        INSERT INTO riot_links (discord_id, puuid, game_name, tag_line)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (discord_id) DO UPDATE SET
            puuid = excluded.puuid,
            game_name = excluded.game_name,
            tag_line = excluded.tag_line
    """, (discord_id, puuid, game_name, tag_line))

# Returns the Riot account info linked to a Discord user, or None if they haven't linked one.
def get_link(discord_id: str) -> dict | None:
    row = _execute(
        "SELECT puuid, game_name, tag_line FROM riot_links WHERE discord_id = %s",
        (discord_id,)
    ).fetchone()
    if row:
        return {"puuid": row[0], "game_name": row[1], "tag_line": row[2]}
    return None

# Removes a user's linked Riot account. Returns False if they had none.
def delete_link(discord_id: str) -> bool:
    return _execute("DELETE FROM riot_links WHERE discord_id = %s", (discord_id,)).rowcount > 0

# Toggles a user's opt-in status. If they were opted in they are removed, and vice versa.
# Returns True if the user is now opted in, False if they are now opted out.
def toggle_user_opt_in(discord_id: str) -> bool:
    deleted = _execute(
        "DELETE FROM opted_in_users WHERE discord_id = %s", (discord_id,)
    ).rowcount
    if deleted:
        return False  # opted out
    _execute(
        "INSERT INTO opted_in_users (discord_id) VALUES (%s) ON CONFLICT DO NOTHING",
        (discord_id,)
    )
    return True  # opted in

# Returns True if the user is currently opted in to bot interactions, False otherwise.
def is_user_opted_in(discord_id: str) -> bool:
    row = _execute(
        "SELECT 1 FROM opted_in_users WHERE discord_id = %s", (discord_id,)
    ).fetchone()
    return row is not None

# Discord ids of everyone opted in, for checking a whole server at once.
def get_opted_in_ids() -> set[str]:
    return {r[0] for r in _execute("SELECT discord_id FROM opted_in_users").fetchall()}

# Returns every linked Riot account across all users as a list of dicts.
def get_all_links() -> list[dict]:
    rows = _execute(
        "SELECT discord_id, puuid, game_name, tag_line FROM riot_links"
    ).fetchall()
    return [
        {"discord_id": r[0], "puuid": r[1], "game_name": r[2], "tag_line": r[3]}
        for r in rows
    ]

# Adds a tracked game for a server. Returns False if the server already tracks it (any casing).
def add_tracked_game(guild_id: str, game_name: str, message: str | None, added_by: str) -> bool:
    return _execute("""
        INSERT INTO tracked_games (guild_id, game_name, message, added_by)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (guild_id, lower(game_name)) DO NOTHING
    """, (guild_id, game_name, message, added_by)).rowcount > 0

# Removes a server's tracked game (any casing). Returns False if it wasn't tracked.
def remove_tracked_game(guild_id: str, game_name: str) -> bool:
    return _execute(
        "DELETE FROM tracked_games WHERE guild_id = %s AND lower(game_name) = lower(%s)",
        (guild_id, game_name)
    ).rowcount > 0

# Returns every server's added games as (guild_id, game_name, message) rows.
def get_all_tracked_games() -> list[tuple[str, str, str | None]]:
    return _execute("SELECT guild_id, game_name, message FROM tracked_games").fetchall()

def save_steam_link(discord_id: str, steam_id: str) -> None:
    _execute("""
        INSERT INTO steam_links (discord_id, steam_id) VALUES (%s, %s)
        ON CONFLICT (discord_id) DO UPDATE SET steam_id = excluded.steam_id
    """, (discord_id, steam_id))

def get_steam_link(discord_id: str) -> str | None:
    row = _execute("SELECT steam_id FROM steam_links WHERE discord_id = %s", (discord_id,)).fetchone()
    return row[0] if row else None

# Every linked Steam account as {discord_id: steam_id}, for server-wide boards like /deadlock leaderboard.
def get_all_steam_links() -> dict[str, str]:
    return dict(_execute("SELECT discord_id, steam_id FROM steam_links").fetchall())

# Returns False if the user had no linked Steam account.
def delete_steam_link(discord_id: str) -> bool:
    return _execute("DELETE FROM steam_links WHERE discord_id = %s", (discord_id,)).rowcount > 0

# Opens a play session and returns its id. The start is moved up to the end of the user's previous
# session for that game, so a session reopened after a restart doesn't count the same time twice.
def open_game_session(discord_id: str, game_name: str, started_at: datetime) -> int:
    return _execute("""
        INSERT INTO game_sessions (discord_id, game_name, started_at, last_seen)
        SELECT %s, %s, GREATEST(%s, COALESCE(MAX(ended_at), %s)), now()
        FROM game_sessions WHERE discord_id = %s AND lower(game_name) = lower(%s)
        RETURNING id
    """, (discord_id, game_name, started_at, started_at, discord_id, game_name)).fetchone()[0]

def close_game_session(session_id: int) -> None:
    _execute(
        "UPDATE game_sessions SET ended_at = now(), last_seen = now() WHERE id = %s AND ended_at IS NULL",
        (session_id,)
    )

def touch_open_game_sessions() -> None:
    _execute("UPDATE game_sessions SET last_seen = now() WHERE ended_at IS NULL")

# Closes sessions left open when the bot stopped, at the last time they were confirmed.
def close_stale_game_sessions() -> None:
    _execute("UPDATE game_sessions SET ended_at = last_seen WHERE ended_at IS NULL")

# Seconds a user played a game since `since`, counting only finished sessions (an open one is the
# session that's just starting).
def get_recorded_playtime(discord_id: str, game_name: str, since: datetime) -> float:
    row = _execute("""
        SELECT COALESCE(SUM(EXTRACT(EPOCH FROM ended_at - GREATEST(started_at, %s))), 0)
        FROM game_sessions
        WHERE discord_id = %s AND lower(game_name) = lower(%s)
          AND ended_at IS NOT NULL AND ended_at > %s
    """, (since, discord_id, game_name, since)).fetchone()
    return float(row[0])

# When session recording began (the earliest recorded session), or None if nothing is recorded yet.
def get_recording_start() -> datetime | None:
    return _execute("SELECT MIN(started_at) FROM game_sessions").fetchone()[0]

# Flips whether game pings @mention this user. Returns True if they're now mentioned.
def toggle_ping_mentions(discord_id: str) -> bool:
    if _execute("DELETE FROM ping_mention_users WHERE discord_id = %s", (discord_id,)).rowcount:
        return False
    _execute("INSERT INTO ping_mention_users (discord_id) VALUES (%s) ON CONFLICT DO NOTHING", (discord_id,))
    return True

def wants_ping_mentions(discord_id: str) -> bool:
    return _execute("SELECT 1 FROM ping_mention_users WHERE discord_id = %s", (discord_id,)).fetchone() is not None

# Leaderboard settings, each leaving the server's other settings alone.
def set_leaderboard_enabled(guild_id: str, enabled: bool) -> None:
    _execute("""
        INSERT INTO guild_settings (guild_id, leaderboard_enabled) VALUES (%s, %s)
        ON CONFLICT (guild_id) DO UPDATE SET leaderboard_enabled = excluded.leaderboard_enabled
    """, (guild_id, enabled))

def set_leaderboard_tz(guild_id: str, tz: str | None) -> None:
    _execute("""
        INSERT INTO guild_settings (guild_id, leaderboard_tz) VALUES (%s, %s)
        ON CONFLICT (guild_id) DO UPDATE SET leaderboard_tz = excluded.leaderboard_tz
    """, (guild_id, tz))

def set_leaderboard_last_week(guild_id: str, week_start: date) -> None:
    _execute("""
        INSERT INTO guild_settings (guild_id, leaderboard_last_week) VALUES (%s, %s)
        ON CONFLICT (guild_id) DO UPDATE SET leaderboard_last_week = excluded.leaderboard_last_week
    """, (guild_id, week_start))

# Play sessions of these users that overlap [start, end), as (discord_id, game_name, started_at, ended_at).
# ended_at is None for sessions still going.
def get_sessions_between(discord_ids: list[str], start: datetime, end: datetime) -> list[tuple]:
    if not discord_ids:
        return []
    return _execute("""
        SELECT discord_id, game_name, started_at, ended_at FROM game_sessions
        WHERE discord_id = ANY(%s) AND started_at < %s AND (ended_at IS NULL OR ended_at > %s)
    """, (discord_ids, end, start)).fetchall()

def add_ai_usage(month: date, model: str, cost_usd: float) -> None:
    _execute("""
        INSERT INTO ai_usage (month, model, calls, cost_usd) VALUES (%s, %s, 1, %s)
        ON CONFLICT (month, model) DO UPDATE SET
            calls = ai_usage.calls + 1, cost_usd = ai_usage.cost_usd + excluded.cost_usd
    """, (month, model, cost_usd))

# Total spent on AI roasts this month, across models
def get_ai_spend(month: date) -> float:
    row = _execute("SELECT COALESCE(SUM(cost_usd), 0) FROM ai_usage WHERE month = %s", (month,)).fetchone()
    return float(row[0])

def save_leaderboard_captions(guild_id: str, week_start: date, captions: dict[str, str]) -> None:
    for category, caption in captions.items():
        _execute("""
            INSERT INTO leaderboard_captions (guild_id, week_start, category, caption) VALUES (%s, %s, %s, %s)
            ON CONFLICT (guild_id, week_start, category) DO UPDATE SET caption = excluded.caption
        """, (guild_id, week_start, category, caption))

# {category key: caption} for a posted week, empty if it got canned captions
def get_leaderboard_captions(guild_id: str, week_start: date) -> dict[str, str]:
    rows = _execute(
        "SELECT category, caption FROM leaderboard_captions WHERE guild_id = %s AND week_start = %s",
        (guild_id, week_start),
    ).fetchall()
    return dict(rows)

# Saves a server's so-far captions for this week and drops its older weeks
# Replaces a server's so-far captions. leaders maps each category to the #1 player's Discord ID.
def save_sofar_captions(guild_id: str, week_start: date, captions: dict[str, str], leaders: dict[str, str]) -> None:
    _execute("DELETE FROM leaderboard_sofar_captions WHERE guild_id = %s", (guild_id,))
    for category, caption in captions.items():
        _execute("""
            INSERT INTO leaderboard_sofar_captions (guild_id, week_start, category, caption, leader)
            VALUES (%s, %s, %s, %s, %s)
        """, (guild_id, week_start, category, caption, leaders[category]))

# This week's so-far captions as ({category: caption}, {category: #1's Discord ID}, when written),
# or ({}, {}, None) if there are none for this week
def get_sofar_captions(guild_id: str, week_start: date) -> tuple[dict[str, str], dict[str, str], datetime | None]:
    rows = _execute("""
        SELECT category, caption, leader, written_at FROM leaderboard_sofar_captions
        WHERE guild_id = %s AND week_start = %s
    """, (guild_id, week_start)).fetchall()
    if not rows:
        return {}, {}, None
    return {r[0]: r[1] for r in rows}, {r[0]: r[2] for r in rows}, min(r[3] for r in rows)

# (times used, last roast) for /roast me, or (0, None) for someone who's never used it
def get_roast_history(discord_id: str) -> tuple[int, str | None]:
    row = _execute("SELECT uses, last_roast FROM roast_me_history WHERE discord_id = %s", (discord_id,)).fetchone()
    return (row[0], row[1]) if row else (0, None)

def save_roast(discord_id: str, roast: str) -> None:
    _execute("""
        INSERT INTO roast_me_history (discord_id, uses, last_roast) VALUES (%s, 1, %s)
        ON CONFLICT (discord_id) DO UPDATE SET uses = roast_me_history.uses + 1, last_roast = excluded.last_roast
    """, (discord_id, roast))
