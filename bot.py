
import os
import re
import json
import time
import logging
import tempfile
import threading

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import telebot
from telebot import types

import config
import storage as db


# ==========================================
# INITIALIZATION
# ==========================================

if not config.BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable missing!")

bot = telebot.TeleBot(config.BOT_TOKEN, threaded=True)

TZ = ZoneInfo(config.TIMEZONE)

os.makedirs(config.STATE_FILE.parent, exist_ok=True)
os.makedirs(config.BACKUP_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(config.LOG_PATH, encoding="utf-8"),
        logging.StreamHandler()
    ]
)

log = logging.getLogger("auto-poster")

sessions = {}
recovery_waiting = set()

lock = threading.RLock()
publish_lock = threading.Lock()

BATCH_IDLE_SECONDS = 8


# ==========================================
# ADMIN
# ==========================================

def is_admin(uid):
    return int(uid) in db.admins()


def deny(message):

    if not is_admin(message.from_user.id):
        bot.reply_to(
            message,
            "⛔ Unauthorized Access\n"
            "You are not authorized to use this bot."
        )
        return True

    return False


# ==========================================
# MAIN MENU
# ==========================================

def menu():

    keyboard = types.ReplyKeyboardMarkup(
        resize_keyboard=True
    )

    keyboard.row(
        "📤 Bulk Upload",
        "📊 Posting Status"
    )

    keyboard.row(
        "⏸ Pause Posting",
        "▶️ Resume Posting"
    )

    keyboard.row(
        "📢 Set Target Channel",
        "💾 Backup & Recovery"
    )

    keyboard.row(
        "⚙️ Settings",
        "ℹ️ Help"
    )

    return keyboard


def notify(message):

    for uid in db.admins():

        try:
            bot.send_message(
                uid,
                message,
                parse_mode="HTML",
                reply_markup=menu()
            )

        except Exception:
            log.exception("Admin notification failed")


# ==========================================
# SCHEDULER TIMER
# ==========================================

def schedule(minutes=None):

    interval = int(
        minutes if minutes is not None
        else db.get("interval", "30")
    )

    next_time = (
        datetime.now(TZ) +
        timedelta(minutes=interval)
    )

    db.put("next_at", next_time.isoformat())


# ==========================================
# URL EXTRACTION
# ==========================================

def get_url(message):

    caption = message.caption or ""

    for entity in message.caption_entities or []:

        if entity.type == "text_link" and entity.url:
            return entity.url

        if entity.type == "url":
            return caption[
                entity.offset:
                entity.offset + entity.length
            ]

    match = re.search(
        r"https?://[^\s<>()]+",
        caption,
        re.I
    )

    if match:
        return match.group(0).rstrip(".,!?)']}")

    return None


# ==========================================
# BULK KEYBOARDS
# ==========================================

def batch_keyboard(final=False):

    keyboard = types.InlineKeyboardMarkup()

    if final:

        keyboard.row(
            types.InlineKeyboardButton(
                "➕ Upload More",
                callback_data="batch_more"
            ),
            types.InlineKeyboardButton(
                "✅ Confirm & Add",
                callback_data="batch_done"
            )
        )

        keyboard.add(
            types.InlineKeyboardButton(
                "❌ Cancel Upload",
                callback_data="batch_cancel"
            )
        )

    else:

        keyboard.add(
            types.InlineKeyboardButton(
                "❌ Cancel Upload",
                callback_data="batch_cancel"
            )
        )

    return keyboard


def clear_inline(call):

    if not call.message:
        return

    try:
        bot.edit_message_reply_markup(
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            reply_markup=None
        )

    except Exception:
        log.exception("Inline keyboard clearing failed")


# ==========================================
# BULK UPLOAD START
# ==========================================

def start_batch(chat_id, uid):

    with lock:

        if uid in sessions:

            bot.send_message(
                chat_id,
                "⚠️ A bulk session is already active."
            )
            return

        sessions[uid] = {
            "chat": chat_id,
            "added": 0,
            "failed": 0,
            "item_ids": [],
            "current_count": 0,
            "phase": "receiving",
            "timer": None
        }

    bot.send_message(
        chat_id,
        "📤 <b>Bulk Upload Mode ON</b>\n\n"
        "Apni photos unke URL ke saath bhejo.\n"
        "Har photo alag message mein bhejo.\n\n"
        f"Maximum: <b>{config.MAX_ITEMS_PER_BATCH}</b>\n\n"
        "Upload ke dauran Cancel button available rahega.",
        parse_mode="HTML",
        reply_markup=batch_keyboard()
    )


# ==========================================
# BULK IDLE TIMER
# ==========================================

def offer_batch_actions(uid):

    with lock:

        session = sessions.get(uid)

        if not session:
            return

        if session["phase"] != "receiving":
            return

        session["phase"] = "choice"
        session["timer"] = None

        chat_id = session["chat"]
        added = session["added"]
        failed = session["failed"]

    try:

        bot.send_message(
            chat_id,
            "📦 <b>Upload Batch Ready</b>\n\n"
            f"Saved: <b>{added}</b>\n"
            f"Skipped: <b>{failed}</b>\n\n"
            "Choose your next action:",
            parse_mode="HTML",
            reply_markup=batch_keyboard(final=True)
        )

    except Exception:
        log.exception("Could not show bulk action buttons")


def reset_batch_timer(uid):

    with lock:

        session = sessions.get(uid)

        if not session:
            return

        if session["phase"] != "receiving":
            return

        old_timer = session.get("timer")

        if old_timer:
            old_timer.cancel()

        timer = threading.Timer(
            BATCH_IDLE_SECONDS,
            offer_batch_actions,
            args=(uid,)
        )

        timer.daemon = True

        session["timer"] = timer

        timer.start()


# ==========================================
# BULK FINISH
# ==========================================

def finish(uid):

    with lock:

        session = sessions.pop(uid, None)

    if not session:
        return False

    timer = session.get("timer")

    if timer:
        timer.cancel()

    counts = db.counts()

    keyboard = types.InlineKeyboardMarkup()

    keyboard.add(
        types.InlineKeyboardButton(
            "📤 Start New Bulk Upload",
            callback_data="newbatch"
        )
    )

    bot.send_message(
        session["chat"],
        "✅ <b>Bulk Upload Completed</b>\n\n"
        f"Added: <b>{session['added']}</b>\n"
        f"Skipped: <b>{session['failed']}</b>\n"
        f"Pending Queue: <b>{counts['pending']}</b>\n\n"
        "Upload session closed.",
        parse_mode="HTML",
        reply_markup=keyboard
    )

    if (
        counts["pending"] > 0
        and db.get("paused") != "1"
        and not db.get("next_at")
    ):
        schedule()

    return True


# ==========================================
# BULK CANCEL
# ==========================================

def cancel_batch(uid):

    with lock:

        session = sessions.pop(uid, None)

    if not session:
        return False

    timer = session.get("timer")

    if timer:
        timer.cancel()

    with publish_lock:

        removed = db.remove_pending_items(
            session.get("item_ids", [])
        )

    bot.send_message(
        session["chat"],
        "❌ <b>Bulk Upload Cancelled</b>\n\n"
        f"Removed pending items: <b>{removed}</b>\n\n"
        "Already published posts cannot be recalled.",
        parse_mode="HTML",
        reply_markup=menu()
    )

    return True


# ==========================================
# START
# ==========================================

@bot.message_handler(commands=["start"])
def start(message):

    if deny(message):
        return

    bot.send_message(
        message.chat.id,
        "👋 <b>Auto Poster Admin Panel</b>\n\n"
        "Select an option below.",
        parse_mode="HTML",
        reply_markup=menu()
    )


# ==========================================
# BULK MENU
# ==========================================

@bot.message_handler(
    func=lambda m: m.text == "📤 Bulk Upload"
)
def bulk(message):

    if not deny(message):
        start_batch(
            message.chat.id,
            message.from_user.id
        )


# ==========================================
# SETTINGS KEYBOARD
# ==========================================

def settings_keyboard():

    keyboard = types.InlineKeyboardMarkup(
        row_width=2
    )

    keyboard.row(
        types.InlineKeyboardButton(
            "👥 Admin Add",
            callback_data="admins"
        ),
        types.InlineKeyboardButton(
            "⏱ Interval",
            callback_data="interval_menu"
        )
    )

    return keyboard


def interval_keyboard():

    keyboard = types.InlineKeyboardMarkup(
        row_width=3
    )

    keyboard.row(
        types.InlineKeyboardButton(
            "10 Minutes",
            callback_data="interval10"
        ),
        types.InlineKeyboardButton(
            "15 Minutes",
            callback_data="interval15"
        ),
        types.InlineKeyboardButton(
            "30 Minutes",
            callback_data="interval30"
        )
    )

    keyboard.row(
        types.InlineKeyboardButton(
            "50 Minutes",
            callback_data="interval50"
        ),
        types.InlineKeyboardButton(
            "1 Hour",
            callback_data="interval60"
        ),
        types.InlineKeyboardButton(
            "2 Hours",
            callback_data="interval120"
        )
    )

    keyboard.add(
        types.InlineKeyboardButton(
            "✍️ Custom Interval",
            callback_data="custom_interval"
        )
    )

    keyboard.add(
        types.InlineKeyboardButton(
            "⬅️ Back",
            callback_data="settings_home"
        )
    )

    return keyboard


# ==========================================
# CALLBACK ROUTER
# ==========================================

@bot.callback_query_handler(func=lambda call: True)
def callback(call):

    data = call.data or ""
    uid = call.from_user.id

    chat_id = (
        call.message.chat.id
        if call.message
        else uid
    )

    log.info(
        "Callback: %s | User: %s",
        data,
        uid
    )

    # Always acknowledge the Telegram callback immediately. Telegram clients
    # stop showing the loading spinner only after this acknowledgement.
    try:
        bot.answer_callback_query(call.id, text="Processing…")
    except Exception:
        log.exception("Callback acknowledgement failed")

    # Keep the admin check INSIDE the protected block. Previously, an error
    # while reading the JSON state escaped the callback handler completely,
    # leaving the inline button looking as if it did nothing.
    try:
        if not is_admin(uid):
            bot.answer_callback_query(
                call.id,
                text="Admin access required.",
                show_alert=True
            )
            return

        # BULK CANCEL

        if data == "batch_cancel":

            clear_inline(call)

            if not cancel_batch(uid):

                bot.send_message(
                    chat_id,
                    "ℹ️ No active bulk upload session."
                )

            return

        # BULK DONE

        if data in ("batch_done", "finish"):

            clear_inline(call)

            if not finish(uid):

                bot.send_message(
                    chat_id,
                    "ℹ️ No active bulk upload session.",
                    reply_markup=menu()
                )

            return

        # BULK MORE

        if data == "batch_more":

            with lock:

                session = sessions.get(uid)

                if session:

                    old_timer = session.get("timer")

                    session["timer"] = None
                    session["phase"] = "receiving"
                    session["current_count"] = 0

                else:
                    old_timer = None

            if old_timer:
                old_timer.cancel()

            if not session:

                bot.send_message(
                    chat_id,
                    "⚠️ Bulk session expired. Start a new upload."
                )
                return

            clear_inline(call)

            bot.send_message(
                chat_id,
                "➕ <b>Upload More Mode ON</b>\n\n"
                "Next photos aur URLs bhejo.",
                parse_mode="HTML",
                reply_markup=batch_keyboard()
            )

            return

        # NEW BATCH

        if data == "newbatch":

            start_batch(chat_id, uid)
            return

        # CREATE BACKUP

        if data == "backup":

            path = db.backup()

            with open(path, "rb") as backup_file:

                bot.send_document(
                    chat_id,
                    backup_file,
                    caption="✅ Backup created successfully."
                )

            log.info("Manual backup created: %s", path)

            return

        # RECOVERY

        if data == "restore":

            recovery_waiting.add(uid)

            bot.send_message(
                chat_id,
                "♻️ <b>Backup Recovery Mode</b>\n\n"
                "Upload your Auto Poster JSON backup file.\n\n"
                "⚠️ Existing state will be replaced by backup data.\n\n"
                "Cancel: /cancel",
                parse_mode="HTML",
                reply_markup=types.ReplyKeyboardRemove()
            )

            return

        # SETTINGS HOME (including older keyboard aliases)

        if data in ("settings_home", "settings", "back_settings"):

            bot.send_message(
                chat_id,
                "⚙️ <b>Settings</b>\nChoose a setting:",
                parse_mode="HTML",
                reply_markup=settings_keyboard()
            )

            return

        # INTERVAL MENU (including older keyboard aliases)

        if data in ("interval_menu", "interval", "interwork"):

            bot.send_message(
                chat_id,
                "⏱ <b>Posting Interval</b>\n\n"
                f"Current: {db.get('interval', '30')} minutes\n\n"
                "Select interval:",
                parse_mode="HTML",
                reply_markup=interval_keyboard()
            )

            return

        # CUSTOM INTERVAL

        if data == "custom_interval":

            msg = bot.send_message(
                chat_id,
                "✍️ Enter custom interval in minutes.\n\n"
                "Example: 25, 45, 90\n"
                "Minimum: 1 | Maximum: 1440\n\n"
                "Cancel: /cancel"
            )

            bot.register_next_step_handler(
                msg,
                custom_interval
            )

            return

        # PRESET INTERVAL

        match = re.fullmatch(
            r"interval([0-9]+)",
            data
        )

        if match:

            minutes = int(match.group(1))

            if not 1 <= minutes <= 1440:

                bot.send_message(
                    chat_id,
                    "❌ Invalid interval."
                )
                return

            db.put("interval", minutes)

            if (
                db.get("paused") != "1"
                and db.counts()["pending"] > 0
            ):
                schedule(minutes)

            else:
                db.put("next_at", "")

            bot.send_message(
                chat_id,
                f"✅ Interval set to {minutes} minutes.",
                reply_markup=menu()
            )

            return

        # ADMIN LIST

        if data == "admins":

            ids = sorted(db.admins())

            keyboard = types.InlineKeyboardMarkup()

            keyboard.add(
                types.InlineKeyboardButton(
                    "➕ Add Admin",
                    callback_data="addadmin"
                )
            )

            for admin_id in ids:

                if admin_id in config.ADMIN_IDS:
                    continue

                keyboard.add(
                    types.InlineKeyboardButton(
                        f"➖ Remove {admin_id}",
                        callback_data=f"remove:{admin_id}"
                    )
                )

            keyboard.add(
                types.InlineKeyboardButton(
                    "⬅️ Back to Settings",
                    callback_data="settings_home"
                )
            )

            admin_text = "\n".join(
                f"• <code>{admin_id}</code>"
                for admin_id in ids
            )

            bot.send_message(
                chat_id,
                "👥 <b>Admin Management</b>\n\n"
                + (admin_text or "No admins found."),
                parse_mode="HTML",
                reply_markup=keyboard
            )

            return

        # ADD ADMIN

        if data == "addadmin":

            msg = bot.send_message(
                chat_id,
                "👤 Send new admin's numeric Telegram ID.\n\n"
                "Cancel: /cancel"
            )

            bot.register_next_step_handler(
                msg,
                add_admin_step
            )

            return

        # REMOVE ADMIN

        if data.startswith("remove:"):

            admin_id = int(
                data.split(":", 1)[1]
            )

            if admin_id in config.ADMIN_IDS:

                bot.send_message(
                    chat_id,
                    "❌ Config admins cannot be removed."
                )
                return

            if admin_id == uid:

                bot.send_message(
                    chat_id,
                    "❌ You cannot remove yourself."
                )
                return

            db.remove_admin(admin_id)

            bot.send_message(
                chat_id,
                f"✅ Admin {admin_id} removed.",
                reply_markup=menu()
            )

            return

        log.warning("Unmapped inline callback: %r from user %s", data, uid)
        bot.send_message(
            chat_id,
            "⚠️ This button belongs to an older or unsupported menu. "
            "Please open /start and try again.",
            reply_markup=menu()
        )

    except Exception as error:

        log.exception(
            "Callback error: %s",
            data
        )

        try:

            bot.send_message(
                chat_id,
                "❌ <b>Button Action Failed</b>\n\n"
                f"Action: <code>{data}</code>\n"
                f"Error: <code>{str(error)[:300]}</code>",
                parse_mode="HTML",
                reply_markup=menu()
            )

        except Exception:
            log.exception("Error message delivery failed")


# ==========================================
# CUSTOM INTERVAL HANDLER
# ==========================================

def custom_interval(message):

    if not is_admin(message.from_user.id):
        return

    value = (message.text or "").strip().lower()

    if value in ("/cancel", "cancel"):

        bot.reply_to(
            message,
            "❎ Custom interval cancelled.",
            reply_markup=menu()
        )
        return

    try:

        minutes = int(value)

        if not 1 <= minutes <= 1440:
            raise ValueError

    except ValueError:

        msg = bot.reply_to(
            message,
            "⚠️ Enter a number between 1 and 1440.\n"
            "Try again or send /cancel."
        )

        bot.register_next_step_handler(
            msg,
            custom_interval
        )

        return

    db.put("interval", minutes)

    if (
        db.get("paused") != "1"
        and db.counts()["pending"] > 0
    ):
        schedule(minutes)

    else:
        db.put("next_at", "")

    bot.reply_to(
        message,
        f"✅ Custom interval set: {minutes} minutes.",
        reply_markup=menu()
    )


# ==========================================
# ADD ADMIN HANDLER
# ==========================================

def add_admin_step(message):

    if not is_admin(message.from_user.id):
        return

    value = (message.text or "").strip().lower()

    if value in ("/cancel", "cancel"):

        bot.reply_to(
            message,
            "❎ Admin addition cancelled.",
            reply_markup=menu()
        )
        return

    try:

        admin_id = int(value)

        if admin_id <= 0:
            raise ValueError

    except ValueError:

        msg = bot.reply_to(
            message,
            "⚠️ Send a valid positive numeric Telegram ID.\n"
            "Try again or send /cancel."
        )

        bot.register_next_step_handler(
            msg,
            add_admin_step
        )

        return

    db.add_admin(admin_id)

    bot.reply_to(
        message,
        f"✅ Admin <code>{admin_id}</code> added successfully.",
        parse_mode="HTML",
        reply_markup=menu()
    )


# ==========================================
# GLOBAL CANCEL
# ==========================================

@bot.message_handler(commands=["cancel"])
def cancel_command(message):

    uid = message.from_user.id

    if not is_admin(uid):
        return

    was_recovery = uid in recovery_waiting

    recovery_waiting.discard(uid)

    if cancel_batch(uid):
        return

    if was_recovery:

        bot.reply_to(
            message,
            "❎ Backup recovery cancelled.",
            reply_markup=menu()
        )

        return

    bot.reply_to(
        message,
        "❎ Current action cancelled.",
        reply_markup=menu()
    )


# ==========================================
# BACKUP RECOVERY DOCUMENT HANDLER
# ==========================================

@bot.message_handler(content_types=["document"])
def recover_document(message):

    uid = message.from_user.id

    if not is_admin(uid):
        return

    if uid not in recovery_waiting:
        return

    recovery_waiting.discard(uid)

    document = message.document

    filename = document.file_name or ""

    if not filename.lower().endswith(".json"):

        bot.reply_to(
            message,
            "❌ Please upload a JSON backup file.",
            reply_markup=menu()
        )
        return

    if document.file_size and document.file_size > 20 * 1024 * 1024:

        bot.reply_to(
            message,
            "❌ Backup must be smaller than 20 MB.",
            reply_markup=menu()
        )
        return

    temp_path = None

    try:

        info = bot.get_file(document.file_id)

        raw = bot.download_file(info.file_path)

        with tempfile.NamedTemporaryFile(
            mode="wb",
            suffix=".json",
            delete=False
        ) as temp:

            temp.write(raw)
            temp_path = temp.name

        with publish_lock:

            total = db.restore_from_file(temp_path)

            db.put("next_at", "")

            if (
                db.get("paused") != "1"
                and db.counts()["pending"] > 0
            ):
                schedule()

        bot.reply_to(
            message,
            "✅ <b>Recovery Successful!</b>\n\n"
            f"Restored queue items: <b>{total}</b>\n"
            "Posting schedule refreshed.",
            parse_mode="HTML",
            reply_markup=menu()
        )

    except Exception as error:

        log.exception("Backup recovery failed")

        bot.reply_to(
            message,
            f"❌ Recovery failed:\n{str(error)[:300]}",
            reply_markup=menu()
        )

    finally:

        if temp_path and os.path.exists(temp_path):

            try:
                os.unlink(temp_path)

            except OSError:
                log.exception("Temporary file cleanup failed")


# ==========================================
# PHOTO UPLOAD HANDLER
# ==========================================

@bot.message_handler(content_types=["photo"])
def photo(message):

    uid = message.from_user.id

    if not is_admin(uid):
        return

    with lock:

        session = sessions.get(uid)

        if not session:

            bot.reply_to(
                message,
                "Bulk Upload is OFF. Press Bulk Upload first.",
                reply_markup=menu()
            )
            return

        if session["phase"] != "receiving":

            bot.reply_to(
                message,
                "Batch summary already shown.\n"
                "Choose Upload More, Confirm & Add or Cancel."
            )
            return

        if session["current_count"] >= config.MAX_ITEMS_PER_BATCH:

            at_limit = True

        else:
            at_limit = False

    if at_limit:

        offer_batch_actions(uid)
        return

    url = get_url(message)

    if not url:

        with lock:

            session = sessions.get(uid)

            if session:

                session["failed"] += 1
                session["current_count"] += 1

        bot.reply_to(
            message,
            "⚠️ URL not found in photo caption. Item skipped."
        )

    else:

        try:

            item_id = db.add(
                message.photo[-1].file_id,
                url,
                (message.caption or "").replace(
                    url,
                    ""
                ).strip()[:1024]
            )

            with lock:

                session = sessions.get(uid)

                if session:

                    session["added"] += 1
                    session["current_count"] += 1
                    session["item_ids"].append(item_id)

        except Exception:

            log.exception("Queue save failed")

            with lock:

                session = sessions.get(uid)

                if session:

                    session["failed"] += 1
                    session["current_count"] += 1

            bot.reply_to(
                message,
                "❌ File could not be saved. Please retry."
            )

    with lock:

        session = sessions.get(uid)

        reached_limit = bool(
            session
            and session["current_count"] >= config.MAX_ITEMS_PER_BATCH
        )

    if reached_limit:

        offer_batch_actions(uid)

    else:

        reset_batch_timer(uid)


# ==========================================
# POSTING STATUS
# ==========================================

@bot.message_handler(
    func=lambda m: m.text == "📊 Posting Status"
)
def status(message):

    if deny(message):
        return

    counts = db.counts()

    paused = db.get("paused") == "1"

    next_at = db.get("next_at", "")
    last_at = db.get("last_at", "")

    try:

        next_display = (
            datetime.fromisoformat(next_at)
            .astimezone(TZ)
            .strftime("%d %b %Y, %I:%M:%S %p IST")
            if next_at and not paused
            else ("Paused" if paused else "Not scheduled")
        )

    except Exception:
        next_display = "Not scheduled"

    text = (
        "📊 <b>POSTING STATUS</b>\n\n"
        f"Total: <b>{counts['total']}</b>\n"
        f"Published: <b>{counts['published']}</b>\n"
        f"Remaining: <b>{counts['pending']}</b>\n"
        f"Status: <b>{'PAUSED' if paused else 'ACTIVE'}</b>\n"
        f"Interval: <b>{db.get('interval', '30')} minutes</b>\n"
        f"Last Post: <code>{last_at or 'Not posted'}</code>\n"
        f"Next Post: <code>{next_display}</code>"
    )

    bot.send_message(
        message.chat.id,
        text,
        parse_mode="HTML",
        reply_markup=menu()
    )


# ==========================================
# PAUSE POSTING
# ==========================================

@bot.message_handler(
    func=lambda m: m.text == "⏸ Pause Posting"
)
def pause(message):

    if deny(message):
        return

    db.put("paused", "1")
    db.put("next_at", "")

    bot.send_message(
        message.chat.id,
        "⏸ Posting paused.",
        reply_markup=menu()
    )


# ==========================================
# RESUME POSTING
# ==========================================

@bot.message_handler(
    func=lambda m: m.text == "▶️ Resume Posting"
)
def resume(message):

    if deny(message):
        return

    db.put("paused", "0")

    if db.counts()["pending"] > 0:
        schedule()

    bot.send_message(
        message.chat.id,
        "▶️ Posting resumed. Timer restarted.",
        reply_markup=menu()
    )


# ==========================================
# TARGET CHANNEL
# ==========================================

@bot.message_handler(
    func=lambda m: m.text == "📢 Set Target Channel"
)
def channel(message):

    if deny(message):
        return

    msg = bot.send_message(
        message.chat.id,
        "Send channel @username or numeric channel ID.\n"
        "Bot must be an administrator."
    )

    bot.register_next_step_handler(
        msg,
        channel_step
    )


def channel_step(message):

    if not is_admin(message.from_user.id):
        return

    if (message.text or "").strip().lower() == "/cancel":

        bot.reply_to(
            message,
            "❎ Channel setup cancelled.",
            reply_markup=menu()
        )
        return

    try:

        chat = bot.get_chat(message.text.strip())

        me = bot.get_me()

        member = bot.get_chat_member(
            chat.id,
            me.id
        )

        if member.status not in (
            "administrator",
            "creator"
        ):
            raise ValueError(
                "Bot is not an administrator in this channel."
            )

        db.put("channel", str(chat.id))

        bot.reply_to(
            message,
            f"✅ Target channel saved: <code>{chat.id}</code>",
            parse_mode="HTML",
            reply_markup=menu()
        )

    except Exception as error:

        bot.reply_to(
            message,
            f"❌ Could not set channel: {error}",
            reply_markup=menu()
        )


# ==========================================
# BACKUP MENU
# ==========================================

@bot.message_handler(
    func=lambda m: m.text == "💾 Backup & Recovery"
)
def backup_menu(message):

    if deny(message):
        return

    keyboard = types.InlineKeyboardMarkup()

    keyboard.add(
        types.InlineKeyboardButton(
            "💾 Create Backup",
            callback_data="backup"
        )
    )

    keyboard.add(
        types.InlineKeyboardButton(
            "♻️ Recover from Backup File",
            callback_data="restore"
        )
    )

    bot.send_message(
        message.chat.id,
        "💾 <b>Backup & Recovery</b>\n\n"
        "Choose an action:",
        parse_mode="HTML",
        reply_markup=keyboard
    )


# ==========================================
# SETTINGS MENU
# ==========================================

@bot.message_handler(
    func=lambda m: m.text == "⚙️ Settings"
)
def settings(message):

    if deny(message):
        return

    bot.send_message(
        message.chat.id,
        "⚙️ <b>Settings</b>\n\n"
        f"Current interval: {db.get('interval', '30')} minutes\n\n"
        "Choose a setting:",
        parse_mode="HTML",
        reply_markup=settings_keyboard()
    )


# ==========================================
# HELP
# ==========================================

@bot.message_handler(
    func=lambda m: m.text == "ℹ️ Help"
)
def help_msg(message):

    if deny(message):
        return

    bot.send_message(
        message.chat.id,
        "📘 <b>HOW TO USE</b>\n\n"
        "1. Press Bulk Upload.\n"
        "2. Send photos with URLs in captions.\n"
        "3. Wait for batch options.\n"
        "4. Choose Upload More, Confirm & Add or Cancel.\n"
        "5. Set posting interval from Settings.\n"
        "6. Use Backup & Recovery for data protection.",
        parse_mode="HTML",
        reply_markup=menu()
    )


# ==========================================
# POSTING SCHEDULER
# ==========================================

def scheduler():

    while True:

        try:

            if db.get("paused") == "1":
                time.sleep(2)
                continue

            item = db.next_item()

            if not item:

                counts = db.counts()

                if (
                    counts["total"] > 0
                    and counts["pending"] == 0
                    and db.get("empty_notice") != "1"
                ):

                    notify(
                        "ℹ️ <b>All Posts Completed</b>\n"
                        "Queue is empty."
                    )

                    db.put("empty_notice", "1")

                db.put("next_at", "")

                time.sleep(3)
                continue

            next_at = db.get("next_at", "")

            if not next_at:

                schedule()
                time.sleep(2)
                continue

            due = datetime.fromisoformat(next_at).astimezone(TZ)

            if datetime.now(TZ) < due:

                time.sleep(2)
                continue

            if not publish_lock.acquire(False):

                time.sleep(1)
                continue

            try:

                item = db.next_item()

                next_at = db.get("next_at", "")

                if not item or not next_at:
                    continue

                due = datetime.fromisoformat(
                    next_at
                ).astimezone(TZ)

                if datetime.now(TZ) < due:
                    continue

                channel_id = db.get(
                    "channel",
                    config.TARGET_CHANNEL
                )

                if not channel_id:

                    notify(
                        "⚠️ Target channel is not configured."
                    )

                    time.sleep(10)
                    continue

                keyboard = types.InlineKeyboardMarkup()

                keyboard.add(
                    types.InlineKeyboardButton(
                        "Watch Video",
                        url=item["url"],
                        style="success"
                    )
                )

                sent = bot.send_photo(
                    channel_id,
                    item["file_id"],
                    caption=item["caption"] or None,
                    reply_markup=keyboard
                )

                db.published(
                    item["id"],
                    sent.message_id
                )

                remaining = db.counts()["pending"]

                notify(
                    "✅ <b>Post Published Successfully</b>\n"
                    f"Remaining Items: <b>{remaining}</b>"
                )

                if remaining > 0:
                    schedule()
                else:
                    db.put("next_at", "")

            except Exception as error:

                log.exception("Post failed")

                db.put(
                    "next_at",
                    (
                        datetime.now(TZ)
                        + timedelta(minutes=5)
                    ).isoformat()
                )

                notify(
                    "❌ <b>Post Failed</b>\n"
                    f"<code>{str(error)[:350]}</code>"
                )

            finally:

                publish_lock.release()

        except Exception:

            log.exception("Scheduler error")

        time.sleep(2)


# ==========================================
# AUTOMATIC DAILY BACKUP
# ==========================================

def backup_worker():

    last_backup_date = None

    while True:

        try:

            now = datetime.now(TZ)

            if (
                now.hour == config.AUTO_BACKUP_HOUR
                and now.minute == config.AUTO_BACKUP_MINUTE
                and last_backup_date != now.date()
            ):

                path = db.backup()

                for uid in db.admins():

                    try:

                        with open(path, "rb") as backup_file:

                            bot.send_document(
                                uid,
                                backup_file,
                                caption="🌙 Automatic Daily Backup (IST)"
                            )

                    except Exception:
                        log.exception(
                            "Automatic backup delivery failed"
                        )

                last_backup_date = now.date()

        except Exception:

            log.exception("Automatic backup failed")

        time.sleep(20)


# ==========================================
# START BOT
# ==========================================

if __name__ == "__main__":

    db.init()

    if not db.admins():
        raise RuntimeError(
            "Add at least one Telegram numeric ID to config.py."
        )

    # Check bot connection
    try:
        bot_info = bot.get_me()
        log.info(
            "Connected to Telegram as @%s",
            bot_info.username
        )

        # Remove webhook before starting long polling
        webhook_info = bot.get_webhook_info()

        if webhook_info.url:
            log.warning(
                "Active webhook detected. Removing it..."
            )

            bot.remove_webhook()

            log.info(
                "Webhook removed successfully."
            )

    except Exception:
        log.exception(
            "Telegram connection or webhook setup failed."
        )
        raise

    # Start scheduler
    threading.Thread(
        target=scheduler,
        daemon=True
    ).start()

    # Start automatic backup worker
    threading.Thread(
        target=backup_worker,
        daemon=True
    ).start()

    log.info(
        "Auto Poster Started Successfully"
    )

    # Start Telegram polling
    try:
        bot.infinity_polling(
            skip_pending=False,
            timeout=30,
            long_polling_timeout=30,
            logger_level=logging.INFO
        )

    except Exception:
        log.exception(
            "Telegram polling stopped unexpectedly."
        )
        raise
