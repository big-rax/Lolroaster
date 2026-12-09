import os
from dotenv import load_dotenv

# ENV_FILE picks another settings file, e.g. ENV_FILE=.env.dev for the test bot. Only that file is read,
# so a setting it leaves out (like ANTHROPIC_API_KEY) stays off instead of coming from .env.
ENV_FILE = os.getenv("ENV_FILE", ".env")
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ENV_FILE))

TOKEN = os.getenv("DISCORD_TOKEN")
RIOT_API_KEY = os.getenv("RIOT_API_KEY")
STEAM_API_KEY = os.getenv("STEAM_API_KEY")
WORDLE_BOT_ID = 1211781489931452447
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
