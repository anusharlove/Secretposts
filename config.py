import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Add BOT_TOKEN in your hosting platform's Environment Variables.
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is missing!")

ADMIN_IDS = [6095020876, 7331380618]

# Target channel is configured from the Telegram bot menu and saved in state.json.
TARGET_CHANNEL = ""

DEFAULT_POST_INTERVAL_MINUTES = int(
    os.environ.get("DEFAULT_POST_INTERVAL_MINUTES", "30")
)
MAX_ITEMS_PER_BATCH = 100

AUTO_BACKUP_HOUR = 0
AUTO_BACKUP_MINUTE = 0
TIMEZONE = "Asia/Kolkata"

STATE_FILE = BASE_DIR / "data" / "state.json"
BACKUP_DIR = BASE_DIR / "backups"
LOG_PATH = BASE_DIR / "bot.log"
