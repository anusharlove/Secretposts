
import os

# Telegram Bot Token - Hosting Environment Variable
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN environment variable is missing!")

ADMIN_IDS = [6095020876, 7331380618]

# Target channel bot ke andar se configure hoga
TARGET_CHANNEL = ""

DEFAULT_POST_INTERVAL_MINUTES = int(
    os.environ.get("DEFAULT_POST_INTERVAL_MINUTES", "30")
)

MAX_ITEMS_PER_BATCH = 100

AUTO_BACKUP_HOUR = 0
AUTO_BACKUP_MINUTE = 0

TIMEZONE = "Asia/Kolkata"

STATE_FILE = "data/state.json"
BACKUP_DIR = "backups"
LOG_PATH = "bot.log"
