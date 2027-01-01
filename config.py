
import os
from pathlib import Path


# ==========================================
# PROJECT DIRECTORY
# ==========================================

BASE_DIR = Path(__file__).resolve().parent


# ==========================================
# BOT TOKEN
# ==========================================

BOT_TOKEN = os.environ.get(
    "BOT_TOKEN",
    ""
).strip()

if not BOT_TOKEN:

    raise RuntimeError(
        "BOT_TOKEN environment variable is missing!"
    )


# ==========================================
# MAIN ADMINS
# ==========================================

ADMIN_IDS = [
    6095020876,
    7331380618
]


# ==========================================
# TARGET CHANNEL
# ==========================================

TARGET_CHANNEL = ""


# ==========================================
# POSTING SETTINGS
# ==========================================

DEFAULT_POST_INTERVAL_MINUTES = int(
    os.environ.get(
        "DEFAULT_POST_INTERVAL_MINUTES",
        "30"
    )
)

MAX_ITEMS_PER_BATCH = 100


# ==========================================
# AUTOMATIC BACKUP
# ==========================================

AUTO_BACKUP_HOUR = 0
AUTO_BACKUP_MINUTE = 0


# ==========================================
# TIMEZONE
# ==========================================

TIMEZONE = "Asia/Kolkata"


# ==========================================
# DATABASE
# ==========================================

STATE_FILE = (
    BASE_DIR
    / "data"
    / "state.json"
)


# ==========================================
# BACKUP DIRECTORY
# ==========================================

BACKUP_DIR = (
    BASE_DIR
    / "backups"
)


# ==========================================
# LOG FILE
# ==========================================

LOG_PATH = (
    BASE_DIR
    / "bot.log"
)
