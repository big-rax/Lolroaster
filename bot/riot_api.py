from __future__ import annotations
from io import BytesIO
import unicodedata
from PIL import Image
from pyke import Continent, Region, Pyke, DataDragon, exceptions
import aiohttp

# Strips invisible Unicode format characters (e.g. U+2069 bidi isolates, zero-width spaces) that
# sneak in when Riot IDs are copied from the client or Discord, plus surrounding whitespace and a leading '#'.
def clean_riot_id_part(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) != "Cf").strip().lstrip("#").strip()

# Looks up a Riot account plus its NA summoner level and Solo/Duo rank.
# Raises pyke's RiotAPIException on failure so the caller can tell the user what went wrong
# (use riot_error_message to turn it into a reply).
async def get_account_info(api: Pyke, game_name:str, tag_line:str) -> dict:
    game_name, tag_line = clean_riot_id_part(game_name), clean_riot_id_part(tag_line)
    account = await api.account.by_riot_id(Continent.AMERICAS, game_name, tag_line) #game_name is really the players in game username
    summoner = await api.summoner.by_puuid(Region.NA, account["puuid"])
    entries = await api.league.by_puuid(Region.NA, account["puuid"]) #summoner.id contains a lot of info about the summoner, such as level

    rank_info = None
    for entry in entries:
        if entry["queueType"] == "RANKED_SOLO_5x5":
            rank_info = entry
            break

    return {
        "puuid" : account["puuid"],
        "gameName": account["gameName"],
        "tagLine": account["tagLine"],
        "summonerLevel": summoner["summonerLevel"],
        "rank": rank_info,
    }

# Turns an exception from a Riot API call into a message that says what actually went wrong.
# riot_id is the "Name#TAG" the user asked about, used in the not-found message.
def riot_error_message(e: Exception, riot_id: str) -> str:
    code = e.error_code if isinstance(e, exceptions.RiotAPIException) else None
    if code in (401, 403):
        return "The bot's Riot API key is invalid or expired. Reach out to brax to renew it."
    if code == 404:
        return f"Couldn't find an NA League account for {riot_id}. Double-check the name and tag."
    if code == 400:
        return f"Riot rejected {riot_id} as a Riot ID. Check for typos."
    if code == 429:
        return "Riot is rate-limiting the bot right now. Try again in a minute."
    if code is not None and (code == 408 or code >= 500):
        return "Riot's servers aren't responding right now. Try again in a bit."
    return "Something went wrong talking to Riot. Reach out to brax."

async def get_champion_mastery(api: Pyke, ddragon: DataDragon, puuid: str) -> list | None:
    try:
        masteries = await api.champion_mastery.masteries_by_puuid(Region.NA, puuid)
        champions = await ddragon.champion.get_all("en_US")

        result = []
        for mastery in masteries[:3]:
            champ_name = str(mastery["championId"])  # fallback
            for name, data in champions["data"].items():
                if int(data["key"]) == mastery["championId"]:
                    champ_name = name
                    break
            result.append({
                "championName": champ_name,
                "championLevel": mastery["championLevel"],
                "championPoints": mastery["championPoints"],
            })

        return result
    except Exception as e:
        print(f"Riot API ERROR: {e}", flush=True)
        return None
    

# Builds a mastery banner image: 2nd highest champ on the left (small), 1st highest in the
# center (large), 3rd highest on the right (small). Returns a BytesIO PNG ready to attach.
async def build_mastery_banner(masteries: list, patch: str) -> BytesIO:
    center_size = 128
    side_size = 96
    gap = 8
    canvas_w = side_size + gap + center_size + gap + side_size
    canvas_h = center_size

    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

    # layout order: 2nd on left, 1st in center, 3rd on right
    ordered = [masteries[1], masteries[0], masteries[2]]
    sizes = [side_size, center_size, side_size]
    x_positions = [0, side_size + gap, side_size + gap + center_size + gap]

    async with aiohttp.ClientSession() as session:
        for champ, size, x in zip(ordered, sizes, x_positions):
            url = f"https://ddragon.leagueoflegends.com/cdn/{patch}/img/champion/{champ['championName']}.png"
            async with session.get(url) as resp:
                img_data = await resp.read()
            img = Image.open(BytesIO(img_data)).convert("RGBA")
            img = img.resize((size, size), Image.LANCZOS)
            y = (canvas_h - size) // 2
            canvas.paste(img, (x, y))

    output = BytesIO()
    canvas.save(output, format="PNG")
    output.seek(0)
    return output

# Returns the latest LoL patch version string (e.g. "15.1.1") from Data Dragon.
async def get_latest_patch() -> str:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get("https://ddragon.leagueoflegends.com/api/versions.json") as resp:
                versions = await resp.json()
                return versions[0]
    except Exception:
        return "15.1.1"

async def get_champion_name_map() -> dict | None:
    try:
        async with aiohttp.ClientSession() as session:
            # first get the latest version
            async with session.get("https://ddragon.leagueoflegends.com/api/versions.json") as resp:
                versions = await resp.json()
                latest = versions[0]

            # then fetch champion data for that version
            async with session.get(f"https://ddragon.leagueoflegends.com/cdn/{latest}/data/en_US/champion.json") as resp:
                data = await resp.json()

        # build a dict mapping champion ID (int) to champion name (str)
        champion_map = {}
        for champ_name, champ_data in data["data"].items():
            champion_map[int(champ_data["key"])] = champ_name

        return champion_map
    except Exception as e:
        print(f"Data Dragon ERROR: {e}", flush=True)
        return None

TIER_ORDER = [
    "IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM",
    "EMERALD", "DIAMOND", "MASTER", "GRANDMASTER", "CHALLENGER"
]
DIVISION_ORDER = {"IV": 0, "III": 1, "II": 2, "I": 3}

def rank_sort_key(entry: dict) -> tuple:
    if not entry or "tier" not in entry:
        return (-1, -1, -1)
    tier_index = TIER_ORDER.index(entry["tier"])
    division_index = DIVISION_ORDER.get(entry.get("rank", ""), 0)
    return (tier_index, division_index, entry["leaguePoints"])

# Fetches the result of a specific tracked game by PUUID and game ID.
# Checks the 5 most recent matches and returns the one matching game_id, or None if not indexed yet.
async def get_match_result(api: Pyke, puuid: str, game_id: int | None = None) -> dict | None:
    try:
        match_ids = await api.match.match_ids_by_puuid(Continent.AMERICAS, puuid, count=5)
        if not match_ids:
            return None
        for match_id in match_ids:
            match = await api.match.by_match_id(Continent.AMERICAS, match_id)
            if game_id and match["info"].get("gameId") != game_id:
                continue
            participant = next(
                (p for p in match["info"]["participants"] if p["puuid"] == puuid),
                None
            )
            if not participant:
                continue
            return {
                "win": participant["win"],
                "kills": participant["kills"],
                "deaths": participant["deaths"],
                "assists": participant["assists"],
                "championName": participant["championName"],
                "gameDuration": match["info"]["gameDuration"],
            }
        return None
    except Exception as e:
        print(f"Match API ERROR: {e}", flush=True)
        return None

# Fetches the current live game for a player by PUUID.
# Returns the full game data dict if in a game, or None if not in one.
async def get_live_game(api: Pyke, puuid: str) -> dict | None:
    try:
        return await api.spectator.by_puuid(Region.NA, puuid)
    except exceptions.DataNotFound:
        return None

async def get_all_ranks(api: Pyke, puuid: str) -> dict:
    try:
        entries = await api.league.by_puuid(Region.NA, puuid)
        solo = next((e for e in entries if e["queueType"] == "RANKED_SOLO_5x5"), None)
        flex = next((e for e in entries if e["queueType"] == "RANKED_FLEX_SR"), None)
        return {"solo": solo, "flex": flex}
    except Exception as e:
        print(f"Riot API ERROR: {e}", flush=True)
        return {"solo": None, "flex": None}