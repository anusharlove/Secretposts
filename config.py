from pathlib import Path

# All configuration is here. No .env file is used.
BOT_TOKEN = "9160641873:AAEhPDjft-8pmilIYqVA7qBQ2FoF9eEbFw8"
ADMIN_IDS = [6095020876, 7331380618]  # Add multiple numeric Telegram user IDs here.
TARGET_CHANNEL = ""  # Or numeric channel ID, e.g. -1001234567890
DEFAULT_POST_INTERVAL_MINUTES = 30
MAX_ITEMS_PER_BATCH = 100
AUTO_BACKUP_HOUR = 0
AUTO_BACKUP_MINUTE = 0
TIMEZONE = "Asia/Kolkata"
BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "data" / "state.json"
BACKUP_DIR = BASE_DIR / "backups"
LOG_PATH = BASE_DIR / "bot.log"
