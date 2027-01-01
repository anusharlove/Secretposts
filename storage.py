"""JSON-only persistent storage for Telegram Auto Poster. No database engine."""
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
import config

STATE_FILE = Path(config.STATE_FILE)
BACKUP_DIR = Path(config.BACKUP_DIR)
_LOCK = threading.RLock()

DEFAULT_STATE = {
    "version": 1,
    "admins": [],
    "items": [],
    "settings": {
        "paused": "0",
        "interval": str(config.DEFAULT_POST_INTERVAL_MINUTES),
        "channel": str(config.TARGET_CHANNEL or ""),
        "next_at": "",
        "last_at": "",
        "empty_notice": "0"
    },
    "next_item_id": 1
}


def _atomic_json_write(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp, path)


def _read_state():
    if not STATE_FILE.exists():
        state = json.loads(json.dumps(DEFAULT_STATE))
        state["admins"] = sorted({int(x) for x in config.ADMIN_IDS})
        _atomic_json_write(STATE_FILE, state)
        return state
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        state = json.load(f)
    if not isinstance(state, dict) or not isinstance(state.get("items"), list) or not isinstance(state.get("settings"), dict):
        raise ValueError(f"Invalid JSON state file: {STATE_FILE}")
    state.setdefault("version", 1)
    state.setdefault("admins", [])
    state.setdefault("next_item_id", max([int(x.get("id", 0)) for x in state["items"]] + [0]) + 1)
    for key, value in DEFAULT_STATE["settings"].items():
        state["settings"].setdefault(key, value)
    # Config admins are bootstrap admins and are retained across restarts.
    state["admins"] = sorted({int(x) for x in state["admins"]} | {int(x) for x in config.ADMIN_IDS})
    return state


def init():
    with _LOCK:
        state = _read_state()
        _atomic_json_write(STATE_FILE, state)


def _mutate(fn):
    with _LOCK:
        state = _read_state()
        result = fn(state)
        _atomic_json_write(STATE_FILE, state)
        return result


def get(key, default=""):
    with _LOCK:
        return _read_state()["settings"].get(key, default)


def put(key, value):
    return _mutate(lambda s: s["settings"].__setitem__(key, str(value)))


def admins():
    with _LOCK:
        return set(int(x) for x in _read_state()["admins"])


def add_admin(uid):
    uid = int(uid)
    return _mutate(lambda s: s["admins"].append(uid) if uid not in s["admins"] else None)


def remove_admin(uid):
    uid = int(uid)
    return _mutate(lambda s: s.__setitem__("admins", [x for x in s["admins"] if int(x) != uid]))


def counts():
    with _LOCK:
        items = _read_state()["items"]
        published = sum(1 for x in items if x.get("status") == "published")
        pending = sum(1 for x in items if x.get("status") == "pending")
        return {"total": len(items), "pending": pending, "published": published}


def add(file_id, url, caption):
    def op(s):
        item_id = int(s.get("next_item_id", 1))
        s["next_item_id"] = item_id + 1
        s["items"].append({"id": item_id, "file_id": str(file_id), "url": str(url), "caption": str(caption or ""), "status": "pending", "message_id": None, "created": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), "published": None})
        s["settings"]["empty_notice"] = "0"
        return item_id
    return _mutate(op)


def next_item():
    with _LOCK:
        for item in sorted(_read_state()["items"], key=lambda x: int(x["id"])):
            if item.get("status") == "pending":
                return dict(item)
        return None


def published(item_id, message_id):
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    def op(s):
        for item in s["items"]:
            if int(item["id"]) == int(item_id):
                item["status"] = "published"
                item["message_id"] = int(message_id)
                item["published"] = now
                break
        s["settings"]["last_at"] = now
    return _mutate(op)


def backup():
    with _LOCK:
        state = _read_state()
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        path = BACKUP_DIR / f"auto_poster_backup_{stamp}.json"
        _atomic_json_write(path, state)
        return path


def restore_from_file(path):
    """Validate and atomically restore a user-uploaded JSON backup."""
    with _LOCK:
        with open(path, "r", encoding="utf-8") as f:
            restored = json.load(f)
        if not isinstance(restored, dict):
            raise ValueError("Backup must contain a JSON object.")
        if not isinstance(restored.get("items"), list) or not isinstance(restored.get("settings"), dict):
            raise ValueError("Invalid backup structure: items/settings are missing.")
        for item in restored["items"]:
            if not isinstance(item, dict) or not {"id", "file_id", "url", "status"}.issubset(item):
                raise ValueError("Backup contains an invalid queue item; recovery cancelled.")
            if item.get("status") not in ("pending", "published"):
                raise ValueError("Backup contains an unsupported item status.")
        restored.setdefault("version", 1)
        restored.setdefault("next_item_id", max([int(x.get("id", 0)) for x in restored["items"]] + [0]) + 1)
        restored.setdefault("admins", [])
        restored["admins"] = sorted({int(x) for x in restored["admins"]} | {int(x) for x in config.ADMIN_IDS})
        settings = restored["settings"]
        for key, value in DEFAULT_STATE["settings"].items():
            settings.setdefault(key, value)
        # Validate numeric interval before replacing live state.
        interval = int(settings.get("interval", config.DEFAULT_POST_INTERVAL_MINUTES))
        if not 1 <= interval <= 1440:
            raise ValueError("Backup contains an invalid posting interval.")
        _atomic_json_write(STATE_FILE, restored)
        return len(restored["items"])


def remove_pending_items(item_ids):
    """Atomically remove only pending items from a cancelled upload session."""
    wanted = {int(item_id) for item_id in item_ids}
    if not wanted:
        return 0

    def op(state):
        before = len(state["items"])
        state["items"] = [
            item for item in state["items"]
            if not (
                int(item.get("id", -1)) in wanted
                and item.get("status") == "pending"
            )
        ]
        removed = before - len(state["items"])
        if not any(item.get("status") == "pending" for item in state["items"]):
            state["settings"]["next_at"] = ""
        return removed

    return _mutate(op)
