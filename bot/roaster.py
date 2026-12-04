from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import date, datetime, timezone

from . import config  # noqa: F401 (loads .env before the settings below are read)
from .store import add_ai_usage, get_ai_spend

# AI-written roasts. Opus writes the weekly leaderboard captions (once a week per server, worth the
# quality), Haiku writes the on-demand ones (/roast me). Every caller has canned lines to fall back on:
# no API key, over the monthly budget, a timeout, an error or a refusal all just return None.
API_KEY = os.getenv("ANTHROPIC_API_KEY")
LEADERBOARD_MODEL = os.getenv("LEADERBOARD_ROAST_MODEL", "claude-opus-5-5")
ROAST_MODEL = os.getenv("ROAST_MODEL", "claude-haiku-5-5")
MONTHLY_BUDGET = float(os.getenv("AI_MONTHLY_BUDGET", "5"))  # US dollars across all models

# US dollars per million tokens (input, output). Unknown models are priced like Opus to stay on the safe side.
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-haiku-5-5": (0.10, 0.50)}
MAX_CAPTION = 150  # leaderboard captions sit under a field, so they stay short
MAX_ROAST = 300  # /roast me is its own message
# A trailing "Count: about 45 words..." or "(34 words)" note
WORD_COUNT_NOTE = re.compile(
    r"\s*(\(?\b(word\s+)?count\s*:.*|\(\s*(about\s+)?\d+\s*words?[^)]*\))\s*$", re.IGNORECASE
)

SYSTEM = (
    "You write short roasts for a Discord bot that a group of friends added to their own server. "
    "Everyone roasted opted in. Keep it playful: tease the gaming habits in the stats, like a friend "
    "would. No slurs, nothing about appearance, health, race, gender, sexuality or real-life problems, "
    "and no advice. No hashtags, no emoji, no quotation marks."
)

_client = None


def enabled() -> bool:
    return bool(API_KEY)


def _get_client():
    global _client
    if _client is None:
        from anthropic import AsyncAnthropic
        _client = AsyncAnthropic(api_key=API_KEY, max_retries=1)
    return _client


def _month() -> date:
    return datetime.now(timezone.utc).date().replace(day=1)


def _cost(model: str, usage) -> float:
    price_in, price_out = PRICES.get(model, PRICES["claude-opus-5-5"])
    return (usage.input_tokens * price_in + usage.output_tokens * price_out) / 1_000_000


# Tidies a reply and caps its length, cutting at the last full sentence that fits when it can.
def _clean(text: object, limit: int = MAX_CAPTION) -> str | None:
    if not isinstance(text, str):
        return None
    text = " ".join(text.split()).strip().strip('"')
    # Models sometimes tack on a note counting their own words; that isn't part of the roast
    text = WORD_COUNT_NOTE.sub("", text).strip()
    if not text:
        return None
    if len(text) > limit:
        cut = text[:limit]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        text = cut[:end + 1] if end > limit // 2 else cut[:limit - 1].rsplit(" ", 1)[0] + "…"
    return text


# One request to the model; returns the reply's text, or None if anything went wrong.
async def _ask(model: str, prompt: str, max_tokens: int, timeout: float, schema: dict | None = None) -> str | None:
    if not enabled():
        return None
    try:
        if await asyncio.to_thread(get_ai_spend, _month()) >= MONTHLY_BUDGET:
            print("AI roast skipped: monthly budget used up", flush=True)
            return None
    except Exception as e:
        print(f"AI roast skipped: couldn't check the budget ({e})", flush=True)
        return None

    output_config: dict = {"effort": "low"}
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    params = dict(
        model=model, max_tokens=max_tokens, system=SYSTEM, output_config=output_config,
        messages=[{"role": "user", "content": prompt}], timeout=timeout,
    )
    try:
        client = _get_client()
        if "opus" in model:
            # Opus can fall back to another model server-side if it's overloaded
            response = await client.beta.messages.create(
                **params, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            )
        else:
            response = await client.messages.create(**params)
    except Exception as e:
        print(f"AI roast failed ({model}): {type(e).__name__}: {e}", flush=True)
        return None

    try:
        await asyncio.to_thread(add_ai_usage, _month(), response.model, _cost(response.model, response.usage))
    except Exception as e:
        print(f"Couldn't record AI usage: {e}", flush=True)
    if response.stop_reason in ("refusal", "max_tokens"):
        print(f"AI roast dropped ({model}): stop reason {response.stop_reason}", flush=True)
        return None
    return next((block.text for block in response.content if block.type == "text"), None)


# Captions for a weekly leaderboard, one per stat: the finished week, or with so_far, the week in
# progress. stats maps each category key to {"title": ..., "top": ["Name: value", ...]}.
# Returns {key: caption} for the ones that came back, or {}.
async def leaderboard_captions(stats: dict[str, dict], so_far: bool = False) -> dict[str, str]:
    if not stats:
        return {}
    lines = []
    for key, stat in stats.items():
        lines.append(f"[{key}] {stat['title']}")
        lines.extend(f"  {i + 1}. {entry}" for i, entry in enumerate(stat["top"]))
    which = (
        "this week's playtime leaderboard so far (the week isn't over yet)" if so_far
        else "last week's playtime leaderboard"
    )
    prompt = (
        f"Here is {which} for a friend group. For each stat, write one caption "
        "roasting whoever came first, using their name and the numbers. Each caption is one sentence under 20 words, and each one is different.\n\n"
        + "\n".join(lines)
    )
    schema = {
        "type": "object",
        "properties": {key: {"type": "string"} for key in stats},
        "required": list(stats),
        "additionalProperties": False,
    }
    text = await _ask(LEADERBOARD_MODEL, prompt, max_tokens=4000, timeout=90.0, schema=schema)
    if text is None:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        print("AI leaderboard captions weren't valid JSON", flush=True)
        return {}
    captions = {}
    for key in stats:
        caption = _clean(data.get(key)) if isinstance(data, dict) else None
        if caption:
            captions[key] = caption
    return captions


# A roast of one player from their stats (plain text lines). Returns None to use a canned line.
# focus and voice vary the angle between calls; avoid holds recent roasts it shouldn't echo.
async def roast_player(
    name: str, stats: list[str], focus: str, voice: str, avoid: list[str] = ()
) -> str | None:
    prompt = (
        f"Roast {name} based on their gaming this week, in one or two short sentences "
        "that fit in a Discord message without scrolling (aim for about 30 words; don't mention the length). "
        f"Focus on {focus}, and write it in the voice of {voice}.\n\nTheir stats:\n"
        + "\n".join(f"- {s}" for s in stats)
    )
    if avoid:
        prompt += (
            "\n\nThese roasts were already used here. Don't reuse their jokes, comparisons, wording or structure:\n"
            + "\n".join(f"- {a}" for a in avoid)
        )
    return _clean(await _ask(ROAST_MODEL, prompt, max_tokens=1000, timeout=20.0), MAX_ROAST)
