
"""
JSON Storage System
Telegram Auto Poster
"""

import json
import os
import threading

from pathlib import Path
from datetime import datetime, timezone

import config


# ==========================================
# PATHS
# ==========================================

STATE_FILE = Path(config.STATE_FILE)
BACKUP_DIR = Path(config.BACKUP_DIR)

_LOCK = threading.RLock()


# ==========================================
# DEFAULT DATABASE
# ==========================================

DEFAULT_STATE = {
    "version": 1,

    "admins": [],

    "items": [],

    "settings": {
        "paused": "0",
        "interval": str(
            config.DEFAULT_POST_INTERVAL_MINUTES
        ),
        "channel": str(
            config.TARGET_CHANNEL or ""
        ),
        "next_at": "",
        "last_at": "",
        "empty_notice": "0"
    },

    "next_item_id": 1
}


# ==========================================
# DIRECTORY SETUP
# ==========================================

def ensure_directories():

    STATE_FILE.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    BACKUP_DIR.mkdir(
        parents=True,
        exist_ok=True
    )


# ==========================================
# ATOMIC JSON WRITE
# ==========================================

def _atomic_json_write(path, data):

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    temp = path.with_suffix(
        path.suffix + ".tmp"
    )

    try:

        with open(
            temp,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                data,
                file,
                ensure_ascii=False,
                indent=2
            )

            file.flush()
            os.fsync(file.fileno())

        os.replace(temp, path)

    finally:

        if temp.exists():

            try:
                temp.unlink()

            except OSError:
                pass


# ==========================================
# DEFAULT STATE CREATION
# ==========================================

def _new_state():

    state = json.loads(
        json.dumps(DEFAULT_STATE)
    )

    state["admins"] = sorted(
        set(
            int(x)
            for x in config.ADMIN_IDS
        )
    )

    return state


# ==========================================
# READ DATABASE
# ==========================================

def _read_state():

    ensure_directories()

    if not STATE_FILE.exists():

        state = _new_state()

        _atomic_json_write(
            STATE_FILE,
            state
        )

        return state

    with open(
        STATE_FILE,
        "r",
        encoding="utf-8"
    ) as file:

        state = json.load(file)

    if not isinstance(state, dict):
        raise ValueError("Invalid database structure.")

    if not isinstance(
        state.get("items"),
        list
    ):
        raise ValueError("Invalid items list.")

    if not isinstance(
        state.get("settings"),
        dict
    ):
        raise ValueError("Invalid settings.")

    state.setdefault("version", 1)
    state.setdefault("admins", [])

    state.setdefault(
        "next_item_id",
        max(
            [
                int(item.get("id", 0))
                for item in state["items"]
            ] + [0]
        ) + 1
    )

    for key, value in DEFAULT_STATE["settings"].items():

        state["settings"].setdefault(
            key,
            value
        )

    # Keep configured admins permanently.

    state["admins"] = sorted(
        set(
            int(x)
            for x in state["admins"]
        )
        |
        set(
            int(x)
            for x in config.ADMIN_IDS
        )
    )

    max_item_id = max(
        [
            int(item.get("id", 0))
            for item in state["items"]
        ] + [0]
    )

    state["next_item_id"] = max(
        int(state.get("next_item_id", 1)),
        max_item_id + 1
    )

    return state


# ==========================================
# INITIALIZE
# ==========================================

def init():

    with _LOCK:

        state = _read_state()

        _atomic_json_write(
            STATE_FILE,
            state
        )

    return True


# ==========================================
# DATABASE MUTATION
# ==========================================

def _mutate(function):

    with _LOCK:

        state = _read_state()

        result = function(state)

        _atomic_json_write(
            STATE_FILE,
            state
        )

        return result


# ==========================================
# SETTINGS GET
# ==========================================

def get(key, default=""):

    with _LOCK:

        state = _read_state()

        return state["settings"].get(
            key,
            default
        )


# ==========================================
# SETTINGS SAVE
# ==========================================

def put(key, value):

    return _mutate(
        lambda state:
        state["settings"].__setitem__(
            key,
            str(value)
        )
    )


# ==========================================
# ADMIN LIST
# ==========================================

def admins():

    with _LOCK:

        state = _read_state()

        return set(
            int(uid)
            for uid in state["admins"]
        )


# ==========================================
# ADD ADMIN
# ==========================================

def add_admin(uid):

    uid = int(uid)

    if uid <= 0:
        raise ValueError("Invalid Telegram user ID.")

    def operation(state):

        existing = set(
            int(x)
            for x in state["admins"]
        )

        existing.add(uid)

        state["admins"] = sorted(existing)

        return True

    return _mutate(operation)


# ==========================================
# REMOVE ADMIN
# ==========================================

def remove_admin(uid):

    uid = int(uid)

    def operation(state):

        if uid in config.ADMIN_IDS:
            raise ValueError(
                "Configured admin cannot be removed."
            )

        state["admins"] = [
            int(x)
            for x in state["admins"]
            if int(x) != uid
        ]

        return True

    return _mutate(operation)


# ==========================================
# QUEUE COUNTS
# ==========================================

def counts():

    with _LOCK:

        items = _read_state()["items"]

        published_count = sum(
            1
            for item in items
            if item.get("status") == "published"
        )

        pending_count = sum(
            1
            for item in items
            if item.get("status") == "pending"
        )

        return {
            "total": len(items),
            "pending": pending_count,
            "published": published_count
        }


# ==========================================
# ADD QUEUE ITEM
# ==========================================

def add(file_id, url, caption):

    def operation(state):

        item_id = int(
            state.get("next_item_id", 1)
        )

        state["next_item_id"] = item_id + 1

        item = {
            "id": item_id,

            "file_id": str(file_id),

            "url": str(url),

            "caption": str(caption or ""),

            "status": "pending",

            "message_id": None,

            "created": datetime.now(
                timezone.utc
            ).astimezone().isoformat(
                timespec="seconds"
            ),

            "published": None
        }

        state["items"].append(item)

        state["settings"]["empty_notice"] = "0"

        return item_id

    return _mutate(operation)


# ==========================================
# NEXT PENDING ITEM
# ==========================================

def next_item():

    with _LOCK:

        items = _read_state()["items"]

        pending = sorted(
            [
                item
                for item in items
                if item.get("status") == "pending"
            ],
            key=lambda item: int(item["id"])
        )

        if not pending:
            return None

        return dict(pending[0])


# ==========================================
# MARK PUBLISHED
# ==========================================

def published(item_id, message_id):

    now = datetime.now().astimezone().isoformat(
        timespec="seconds"
    )

    def operation(state):

        found = False

        for item in state["items"]:

            if int(item["id"]) == int(item_id):

                item["status"] = "published"

                item["message_id"] = int(message_id)

                item["published"] = now

                found = True

                break

        if not found:
            raise ValueError(
                f"Queue item {item_id} not found."
            )

        state["settings"]["last_at"] = now

        return True

    return _mutate(operation)


# ==========================================
# CREATE BACKUP
# ==========================================

def backup():

    with _LOCK:

        ensure_directories()

        state = _read_state()

        timestamp = datetime.now().strftime(
            "%Y%m%d_%H%M%S_%f"
        )

        path = (
            BACKUP_DIR
            /
            f"auto_poster_backup_{timestamp}.json"
        )

        _atomic_json_write(
            path,
            state
        )

        return path


# ==========================================
# VALIDATE BACKUP
# ==========================================

def _validate_backup(restored):

    if not isinstance(restored, dict):

        raise ValueError(
            "Backup must contain a JSON object."
        )

    if not isinstance(
        restored.get("items"),
        list
    ):

        raise ValueError(
            "Backup items are missing."
        )

    if not isinstance(
        restored.get("settings"),
        dict
    ):

        raise ValueError(
            "Backup settings are missing."
        )

    valid_ids = []

    for item in restored["items"]:

        if not isinstance(item, dict):

            raise ValueError(
                "Invalid queue item."
            )

        required = {
            "id",
            "file_id",
            "url",
            "status"
        }

        if not required.issubset(item):

            raise ValueError(
                "Backup queue item is incomplete."
            )

        if item["status"] not in (
            "pending",
            "published"
        ):

            raise ValueError(
                "Unsupported queue status."
            )

        item_id = int(item["id"])

        if item_id <= 0:
            raise ValueError("Invalid queue item ID.")

        valid_ids.append(item_id)

    if len(valid_ids) != len(set(valid_ids)):

        raise ValueError(
            "Duplicate queue item IDs found."
        )

    interval = int(
        restored["settings"].get(
            "interval",
            config.DEFAULT_POST_INTERVAL_MINUTES
        )
    )

    if not 1 <= interval <= 1440:

        raise ValueError(
            "Invalid posting interval in backup."
        )

    return True


# ==========================================
# RESTORE BACKUP
# ==========================================

def restore_from_file(path):

    with _LOCK:

        with open(
            path,
            "r",
            encoding="utf-8"
        ) as file:

            restored = json.load(file)

        _validate_backup(restored)

        restored.setdefault(
            "version",
            1
        )

        restored.setdefault(
            "admins",
            []
        )

        restored["admins"] = sorted(
            set(
                int(x)
                for x in restored["admins"]
            )
            |
            set(
                int(x)
                for x in config.ADMIN_IDS
            )
        )

        for key, value in DEFAULT_STATE["settings"].items():

            restored["settings"].setdefault(
                key,
                value
            )

        max_id = max(
            [
                int(item["id"])
                for item in restored["items"]
            ] + [0]
        )

        restored["next_item_id"] = max(
            int(restored.get("next_item_id", 1)),
            max_id + 1
        )

        _atomic_json_write(
            STATE_FILE,
            restored
        )

        return len(restored["items"])


# ==========================================
# CANCEL BULK PENDING ITEMS
# ==========================================

def remove_pending_items(item_ids):

    wanted = {
        int(item_id)
        for item_id in item_ids
    }

    if not wanted:
        return 0

    def operation(state):

        before = len(state["items"])

        state["items"] = [

            item
            for item in state["items"]

            if not (
                int(item.get("id", -1)) in wanted
                and item.get("status") == "pending"
            )
        ]

        removed = before - len(state["items"])

        if not any(
            item.get("status") == "pending"
            for item in state["items"]
        ):

            state["settings"]["next_at"] = ""

        return removed

    return _mutate(operation)


# ==========================================
# EXPORT STATE
# ==========================================

def export_state():

    with _LOCK:

        return json.loads(
            json.dumps(
                _read_state()
            )
        )
