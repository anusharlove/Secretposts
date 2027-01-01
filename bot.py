import logging, re, threading, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import telebot
from telebot import types
import config, storage as db

if not config.BOT_TOKEN:
    raise RuntimeError('BOT_TOKEN hosting Environment Variables me set karo.')
bot=telebot.TeleBot(config.BOT_TOKEN, threaded=True)
TZ=ZoneInfo(config.TIMEZONE)
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s',handlers=[logging.FileHandler(config.LOG_PATH,encoding='utf-8'),logging.StreamHandler()])
log=logging.getLogger('auto-poster')
sessions={}; recovery_waiting=set(); lock=threading.RLock(); publish_lock=threading.Lock()
BATCH_IDLE_SECONDS = 8

def is_admin(uid): return int(uid) in db.admins()
def deny(m):
    if not is_admin(m.from_user.id):
        bot.reply_to(m,'⛔ Unauthorized Access\nYou are not authorized to use this bot.')
        return True
    return False
def menu():
    k=types.ReplyKeyboardMarkup(resize_keyboard=True)
    k.row('📤 Bulk Upload','📊 Posting Status')
    k.row('⏸ Pause Posting','▶️ Resume Posting')
    k.row('📢 Set Target Channel','💾 Backup & Recovery')
    k.row('⚙️ Settings','ℹ️ Help')
    return k
def notify(text):
    for uid in db.admins():
        try: bot.send_message(uid,text,parse_mode='HTML',reply_markup=menu())
        except Exception: log.exception('Admin notification failed')
def schedule(minutes=None):
    interval = int(minutes if minutes is not None else db.get('interval', '30'))
    db.put('next_at',(datetime.now(TZ)+timedelta(minutes=interval)).isoformat())
def get_url(m):
    cap=m.caption or ''
    for e in (m.caption_entities or []):
        if e.type=='text_link' and e.url: return e.url
        if e.type=='url': return cap[e.offset:e.offset+e.length]
    x=re.search(r'https?://[^\s<>()]+',cap,re.I)
    return x.group(0).rstrip('.,!?)\']}') if x else None
def _batch_keyboard(final=False):
    k = types.InlineKeyboardMarkup()
    if final:
        k.row(
            types.InlineKeyboardButton('➕ Upload More', callback_data='batch_more'),
            types.InlineKeyboardButton('✅ Done', callback_data='batch_done')
        )
        k.add(types.InlineKeyboardButton('❌ Cancel Upload', callback_data='batch_cancel'))
    else:
        k.add(types.InlineKeyboardButton('❌ Cancel Upload', callback_data='batch_cancel'))
    return k

def _offer_batch_actions(uid):
    with lock:
        session = sessions.get(uid)
        if not session or session.get('phase') != 'receiving':
            return
        session['phase'] = 'choice'
        session['timer'] = None
        chat = session['chat']
        added = session['added']
        failed = session['failed']
    bot.send_message(
        chat,
        f'📦 <b>Upload batch ready</b>\n\n'
        f'Saved: <b>{added}</b>\nSkipped: <b>{failed}</b>\n\n'
        'Is batch ke saare files upload ho gaye? Ab next action choose karo:',
        parse_mode='HTML',
        reply_markup=_batch_keyboard(final=True)
    )

def _reset_batch_idle_timer(uid):
    with lock:
        session = sessions.get(uid)
        if not session or session.get('phase') != 'receiving':
            return
        old_timer = session.get('timer')
        if old_timer:
            old_timer.cancel()
        timer = threading.Timer(BATCH_IDLE_SECONDS, _offer_batch_actions, args=(uid,))
        timer.daemon = True
        session['timer'] = timer
        timer.start()

def start_batch(chat,uid):
    with lock:
        if uid in sessions:
            bot.send_message(chat,'⚠️ A batch is already active. Use its buttons first.')
            return
        sessions[uid] = {
            'chat': chat, 'added': 0, 'failed': 0,
            'item_ids': [], 'current_count': 0, 'phase': 'receiving', 'timer': None
        }
    bot.send_message(
        chat,
        f'📤 <b>Bulk Upload Mode ON</b>\n\n'
        'Ab apni photos unke URL ke saath upload/forward karo. Har file alag message mein bhej sakte ho. '
        f'Maximum: <b>{config.MAX_ITEMS_PER_BATCH} items</b>.\n\n'
        f'Last file ke {BATCH_IDLE_SECONDS} seconds baad batch summary aur Upload More / Done / Cancel buttons aayenge. '
        'Upload ke beech Cancel button se current bulk session cancel kar sakte ho.',
        parse_mode='HTML',
        reply_markup=_batch_keyboard(final=False)
    )

def finish(uid):
    with lock:
        session = sessions.pop(uid, None)
    if not session:
        return False
    timer = session.get('timer')
    if timer:
        timer.cancel()
    counts = db.counts()
    k = types.InlineKeyboardMarkup()
    k.add(types.InlineKeyboardButton('📤 Start New Bulk Upload', callback_data='newbatch'))
    bot.send_message(
        session['chat'],
        f'✅ <b>Bulk Upload Completed</b>\n\n'
        f'Added: <b>{session["added"]}</b>\n'
        f'Skipped: <b>{session["failed"]}</b>\n'
        f'Pending Queue: <b>{counts["pending"]}</b>\n\n'
        'Upload session is now closed.',
        parse_mode='HTML',
        reply_markup=k
    )
    return True

def cancel_batch(uid):
    with lock:
        session = sessions.pop(uid, None)
    if not session:
        return False
    timer = session.get('timer')
    if timer:
        timer.cancel()
    with publish_lock:
        removed = db.remove_pending_items(session.get('item_ids', []))
    bot.send_message(
        session['chat'],
        f'❌ <b>Bulk Upload Cancelled</b>\n\n'
        f'Removed from pending queue: <b>{removed}</b>\n'
        'Already published items cannot be recalled.',
        parse_mode='HTML',
        reply_markup=menu()
    )
    return True

@bot.message_handler(commands=['start'])
def start(m):
    if deny(m): return
    bot.send_message(m.chat.id,'👋 <b>Auto Poster Admin Panel</b>\nSelect an option below.',parse_mode='HTML',reply_markup=menu())

@bot.message_handler(func=lambda m:m.text=='📤 Bulk Upload')
def bulk(m):
    if not deny(m): start_batch(m.chat.id,m.from_user.id)

@bot.callback_query_handler(func=lambda c: True)
def callback(c):
    """Single catch-all callback router: every inline button gets an answer."""
    data = c.data or ""
    chat_id = c.message.chat.id if c.message else c.from_user.id

    # Answer immediately so Telegram never leaves the button spinner running.
    try:
        bot.answer_callback_query(c.id)
    except Exception:
        log.exception("Could not acknowledge callback query")

    try:
        if not is_admin(c.from_user.id):
            bot.send_message(chat_id, "⛔ Unauthorized: admin access required.")
            return

        if data in ("finish", "batch_done"):
            try:
                bot.edit_message_reply_markup(chat_id, c.message.message_id, reply_markup=None)
            except Exception:
                pass
            if not finish(c.from_user.id):
                bot.send_message(chat_id, "ℹ️ Koi active bulk upload session nahi hai.", reply_markup=menu())
            return

        if data == "batch_cancel":
            try:
                bot.edit_message_reply_markup(chat_id, c.message.message_id, reply_markup=None)
            except Exception:
                pass
            if not cancel_batch(c.from_user.id):
                bot.send_message(chat_id, "ℹ️ Cancel karne ke liye koi active bulk upload nahi hai.", reply_markup=menu())
            return

        if data == "batch_more":
            with lock:
                session = sessions.get(c.from_user.id)
                if session:
                    session["phase"] = "receiving"
                    session["current_count"] = 0
                    old_timer = session.get("timer")
                    session["timer"] = None
                else:
                    old_timer = None
            if old_timer:
                old_timer.cancel()
            if not session:
                bot.send_message(chat_id, "⚠️ Bulk session expire ho gaya. Naya Bulk Upload start karo.", reply_markup=menu())
                return
            try:
                bot.edit_message_reply_markup(chat_id, c.message.message_id, reply_markup=None)
            except Exception:
                pass
            bot.send_message(
                chat_id,
                "➕ <b>Upload More mode ON</b>\nNext batch ki files bhejo. Last file ke baad summary aayegi.",
                parse_mode="HTML",
                reply_markup=_batch_keyboard(final=False)
            )
            return

        if data == "newbatch":
            start_batch(chat_id, c.from_user.id)
            return

        if data == "backup":
            try:
                path = db.backup()
                with open(path, "rb") as backup_file:
                    bot.send_document(chat_id, backup_file, caption="✅ Manual backup created successfully.")
            except Exception as exc:
                log.exception("Manual backup failed")
                bot.send_message(chat_id, f"❌ Manual backup failed: {str(exc)[:300]}", reply_markup=menu())
            return

        if data == "restore":
            recovery_waiting.add(c.from_user.id)
            bot.send_message(
                chat_id,
                "♻️ <b>Recovery mode ON</b>\nAb apni Auto Poster backup .json file document ke roop mein upload karo.\nCurrent state backup se replace hogi.",
                parse_mode="HTML"
            )
            return

        if data == "settings_home":
            bot.send_message(chat_id, "⚙️ <b>Settings</b>\nChoose a setting:", parse_mode="HTML", reply_markup=settings_keyboard())
            return

        if data == "interval_menu":
            bot.send_message(
                chat_id,
                f"⏱ <b>Posting Interval</b>\nCurrent: <b>{db.get('interval', '30')} minutes</b>\n\nPreset choose karo ya Custom par click karke minutes type karo.",
                parse_mode="HTML",
                reply_markup=interval_keyboard()
            )
            return

        if data == "custom_interval":
            msg = bot.send_message(
                chat_id,
                "⏱ Custom interval minutes mein bhejo (1–1440). Example: 1, 2, 3.\nCancel karne ke liye /cancel bhejo."
            )
            bot.register_next_step_handler(msg, custom_interval)
            return

        interval_match = re.fullmatch(r"interval(\d+)", data)
        if interval_match:
            minutes = int(interval_match.group(1))
            if not 1 <= minutes <= 1440:
                bot.send_message(chat_id, "❌ Interval 1 se 1440 minutes ke beech hona chahiye.", reply_markup=menu())
                return
            db.put("interval", minutes)
            if db.get("paused") != "1" and db.counts()["pending"]:
                schedule(minutes)
            else:
                db.put("next_at", "")
            bot.send_message(
                chat_id,
                f"✅ Posting interval <b>{minutes} minute(s)</b> set ho gaya.",
                parse_mode="HTML",
                reply_markup=menu()
            )
            return

        if data == "admins":
            ids = sorted(db.admins())
            keyboard = types.InlineKeyboardMarkup()
            keyboard.add(types.InlineKeyboardButton("➕ Add Admin", callback_data="addadmin"))
            keyboard.add(types.InlineKeyboardButton("⬅️ Back to Settings", callback_data="settings_home"))
            for admin_id in ids:
                keyboard.add(types.InlineKeyboardButton(
                    f"➖ Remove {admin_id}", callback_data=f"remove:{admin_id}"
                ))
            bot.send_message(
                chat_id,
                "👥 <b>Admin IDs</b>\n" + "\n".join(f"<code>{x}</code>" for x in ids),
                parse_mode="HTML",
                reply_markup=keyboard
            )
            return

        if data == "addadmin":
            msg = bot.send_message(chat_id, "New admin ka numeric Telegram user ID bhejo. Cancel ke liye /cancel.")
            bot.register_next_step_handler(msg, add_admin_step)
            return

        if data.startswith("remove:"):
            admin_id = int(data.split(":", 1)[1])
            if admin_id == c.from_user.id:
                bot.send_message(chat_id, "❌ Apna khud ka admin access remove nahi kar sakte.")
                return
            db.remove_admin(admin_id)
            bot.send_message(chat_id, f"✅ Admin {admin_id} remove ho gaya.", reply_markup=menu())
            return

        bot.send_message(chat_id, f"⚠️ Unknown button action: <code>{data}</code>", parse_mode="HTML")

    except Exception as exc:
        log.exception("Callback action failed: %s", data)
        try:
            bot.send_message(
                chat_id,
                f"❌ Button action failed. Please check bot.log.\n<code>{str(exc)[:300]}</code>",
                parse_mode="HTML",
                reply_markup=menu()
            )
        except Exception:
            log.exception("Could not send callback error message")


def custom_interval(m):
    if deny(m): return
    if (m.text or '').strip().lower() in ('/cancel', 'cancel'):
        bot.reply_to(m, '❎ Custom interval cancelled.', reply_markup=menu())
        return
    try:
        n=int((m.text or '').strip())
        if not 1 <= n <= 1440: raise ValueError
    except (TypeError, ValueError):
        msg=bot.reply_to(m,'⚠️ Valid whole number bhejo: 1 se 1440 minutes. Try again.')
        bot.register_next_step_handler(msg,custom_interval)
        return
    db.put('interval', n)
    if db.get('paused') != '1' and db.counts()['pending']:
        schedule(n)
    else:
        db.put('next_at', '')
    bot.reply_to(m, f'✅ Custom interval {n} minute(s) set ho gaya.', reply_markup=menu())
def add_admin_step(m):
    if deny(m): return
    if (m.text or '').strip().lower() in ('/cancel', 'cancel'):
        bot.reply_to(m, '❎ Add Admin cancelled.', reply_markup=menu())
        return
    try:
        uid = int((m.text or '').strip())
        if uid <= 0:
            raise ValueError
    except (TypeError, ValueError):
        msg = bot.reply_to(m, '⚠️ Valid positive numeric Telegram user ID bhejo. Cancel ke liye /cancel.')
        bot.register_next_step_handler(msg, add_admin_step)
        return
    db.add_admin(uid)
    bot.reply_to(m, f'✅ Admin <code>{uid}</code> added.', parse_mode='HTML', reply_markup=menu())

@bot.message_handler(commands=['cancel'])
def cancel_command(m):
    uid = m.from_user.id
    if not is_admin(uid):
        return
    recovery_waiting.discard(uid)
    if cancel_batch(uid):
        return
    bot.reply_to(m, '❎ Current action cancel kar diya gaya.', reply_markup=menu())


@bot.message_handler(content_types=['document'])
def recover_document(m):
    uid=m.from_user.id
    if not is_admin(uid) or uid not in recovery_waiting:
        return
    recovery_waiting.discard(uid)
    doc=m.document
    if not (doc.file_name or '').lower().endswith('.json'):
        bot.reply_to(m,'❌ JSON backup file upload karo. Recovery cancel kar di gayi.',reply_markup=menu())
        return
    if doc.file_size and doc.file_size > 20 * 1024 * 1024:
        bot.reply_to(m,'❌ Backup file 20 MB se chhoti honi chahiye.',reply_markup=menu())
        return
    temp_path=None
    try:
        import json, tempfile, os
        info=bot.get_file(doc.file_id)
        raw=bot.download_file(info.file_path)
        with tempfile.NamedTemporaryFile(mode='wb',suffix='.json',delete=False) as tmp:
            tmp.write(raw); temp_path=tmp.name
        with open(temp_path,'r',encoding='utf-8') as f: json.load(f)
        with publish_lock:
            total=db.restore_from_file(temp_path)
            db.put('next_at','')
            if db.get('paused')!='1' and db.counts()['pending']:
                schedule()
        bot.reply_to(m,f'✅ Recovery successful! Backup se {total} queue item(s) restore hue. Posting schedule refresh kar diya gaya hai.',reply_markup=menu())
    except Exception as e:
        log.exception('Uploaded backup recovery failed')
        bot.reply_to(m,f'❌ Recovery failed: {str(e)[:300]}',reply_markup=menu())
    finally:
        if temp_path:
            try: os.unlink(temp_path)
            except OSError: pass

@bot.message_handler(content_types=['photo'])
def photo(m):
    uid = m.from_user.id
    if not is_admin(uid):
        return
    with lock:
        session = sessions.get(uid)
        if not session:
            bot.reply_to(m, 'Bulk Upload is OFF. Press 📤 Bulk Upload first.', reply_markup=menu())
            return
        if session.get('phase') != 'receiving':
            bot.reply_to(m, 'Batch summary aa chuki hai. Upload More, Done ya Cancel button choose karo.')
            return
        if session.get('current_count', 0) >= config.MAX_ITEMS_PER_BATCH:
            # Show the final batch controls at the configured maximum.
            session['phase'] = 'receiving'
            at_limit = True
        else:
            at_limit = False
    if at_limit:
        _offer_batch_actions(uid)
        return

    url = get_url(m)
    if not url:
        with lock:
            session = sessions.get(uid)
            if session:
                session['failed'] += 1
                session['current_count'] = session.get('current_count', 0) + 1
        bot.reply_to(m, '⚠️ URL not found in this photo caption. Item skipped.')
    else:
        try:
            item_id = db.add(
                m.photo[-1].file_id,
                url,
                (m.caption or '').replace(url, '').strip()[:1024]
            )
            with lock:
                session = sessions.get(uid)
                if session:
                    session['added'] += 1
                    session['current_count'] = session.get('current_count', 0) + 1
                    session['item_ids'].append(item_id)
        except Exception:
            log.exception('Queue save failed')
            with lock:
                session = sessions.get(uid)
                if session:
                    session['failed'] += 1
                    session['current_count'] = session.get('current_count', 0) + 1
            bot.reply_to(m, '❌ File save nahi hui. Please retry.')

    with lock:
        session = sessions.get(uid)
        reached_limit = bool(session and session.get('current_count', 0) >= config.MAX_ITEMS_PER_BATCH)
    if reached_limit:
        _offer_batch_actions(uid)
    else:
        _reset_batch_idle_timer(uid)

@bot.message_handler(func=lambda m:m.text=='📊 Posting Status')
def status(m):
    if deny(m): return
    c=db.counts(); paused=db.get('paused')=='1'; nxt=db.get('next_at',''); last=db.get('last_at','')
    try: nxt=datetime.fromisoformat(nxt).astimezone(TZ).strftime('%d %b %Y, %I:%M:%S %p IST') if nxt and not paused else ('Paused' if paused else 'Not scheduled')
    except Exception: nxt='Not scheduled'
    bot.send_message(m.chat.id,f'📊 <b>POSTING STATUS</b>\n\nTotal: <b>{c["total"]}</b>\nPublished: <b>{c["published"]}</b>\nRemaining: <b>{c["pending"]}</b>\nStatus: <b>{"PAUSED" if paused else "ACTIVE"}</b>\nInterval: <b>{db.get("interval","30")} minutes</b>\nLast Post: <code>{last or "Not posted"}</code>\nNext Post: <code>{nxt}</code>',parse_mode='HTML',reply_markup=menu())

@bot.message_handler(func=lambda m:m.text=='⏸ Pause Posting')
def pause(m):
    if deny(m): return
    db.put('paused','1'); db.put('next_at',''); bot.send_message(m.chat.id,'⏸ Posting paused. Timer stopped.',reply_markup=menu())
@bot.message_handler(func=lambda m:m.text=='▶️ Resume Posting')
def resume(m):
    if deny(m): return
    db.put('paused','0')
    if db.counts()['pending']: schedule()
    bot.send_message(m.chat.id,'▶️ Posting resumed. A fresh interval countdown has started.',reply_markup=menu())

@bot.message_handler(func=lambda m:m.text=='📢 Set Target Channel')
def channel(m):
    if deny(m): return
    msg=bot.send_message(m.chat.id,'Send channel @username or numeric channel ID. Bot must be a channel admin.')
    bot.register_next_step_handler(msg,channel_step)
def channel_step(m):
    if deny(m): return
    try:
        ch=bot.get_chat(m.text.strip()); me=bot.get_me(); member=bot.get_chat_member(ch.id,me.id)
        if member.status not in ('administrator','creator'): raise ValueError('Bot is not an admin in that channel.')
        db.put('channel',str(ch.id)); bot.reply_to(m,f'✅ Target channel saved: <code>{ch.id}</code>',parse_mode='HTML',reply_markup=menu())
    except Exception as e: bot.reply_to(m,f'❌ Could not set channel: {e}',reply_markup=menu())

@bot.message_handler(func=lambda m:m.text=='💾 Backup & Recovery')
def backup_menu(m):
    if deny(m): return
    k=types.InlineKeyboardMarkup(); k.add(types.InlineKeyboardButton('💾 Create Backup',callback_data='backup')); k.add(types.InlineKeyboardButton('♻️ Recover from Backup File',callback_data='restore'))
    bot.send_message(m.chat.id,'💾 <b>Backup & Recovery</b>\nChoose an action:',parse_mode='HTML',reply_markup=k)

def settings_keyboard():
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    keyboard.row(
        types.InlineKeyboardButton('👥 Admin Add', callback_data='admins'),
        types.InlineKeyboardButton('⏱ Interval', callback_data='interval_menu')
    )
    return keyboard


def interval_keyboard():
    keyboard = types.InlineKeyboardMarkup(row_width=3)
    keyboard.row(
        types.InlineKeyboardButton('30 min', callback_data='interval30'),
        types.InlineKeyboardButton('50 min', callback_data='interval50'),
        types.InlineKeyboardButton('60 min', callback_data='interval60')
    )
    keyboard.add(types.InlineKeyboardButton('✍️ Custom (type minutes)', callback_data='custom_interval'))
    keyboard.add(types.InlineKeyboardButton('⬅️ Back to Settings', callback_data='settings_home'))
    return keyboard


@bot.message_handler(func=lambda m:m.text=='⚙️ Settings')
def settings(m):
    if deny(m): return
    bot.send_message(
        m.chat.id,
        f'⚙️ <b>Settings</b>\n\nCurrent interval: <b>{db.get("interval", "30")} minutes</b>\nChoose a setting:',
        parse_mode='HTML',
        reply_markup=settings_keyboard()
    )

@bot.message_handler(func=lambda m:m.text=='ℹ️ Help')
def help_msg(m):
    if deny(m): return
    bot.send_message(m.chat.id,'📘 <b>How to use</b>\n1. Press Bulk Upload.\n2. Forward each photo with its URL in the same caption.\n3. After the last file, wait 5 seconds for Upload More / Done / Cancel buttons.\n4. Posts publish with a Watch Video button.\n5. Settings mein Admin Add ya Interval choose karo. Custom interval ke liye minutes type karo.',parse_mode='HTML',reply_markup=menu())

def scheduler():
    while True:
        try:
            if db.get('paused')=='1': time.sleep(2); continue
            item=db.next_item()
            if not item:
                if db.counts()['pending']==0 and db.get('empty_notice')!='1' and db.counts()['total']>0:
                    notify('ℹ️ <b>All Posts Completed</b>\nNo items are currently available. The bot is idle and waiting for a new bulk upload.')
                    db.put('empty_notice','1')
                db.put('next_at',''); time.sleep(3); continue
            nxt=db.get('next_at','')
            if not nxt: schedule(); time.sleep(2); continue
            if datetime.now(TZ)<datetime.fromisoformat(nxt).astimezone(TZ): time.sleep(2); continue
            if not publish_lock.acquire(False): time.sleep(1); continue
            try:
                # Re-read the next item and due time under lock.
                item=db.next_item(); nxt=db.get('next_at','')
                if not item or not nxt or datetime.now(TZ)<datetime.fromisoformat(nxt).astimezone(TZ): continue
                ch=db.get('channel',config.TARGET_CHANNEL)
                if not ch: notify('⚠️ Target channel is not configured.'); time.sleep(10); continue
                markup=types.InlineKeyboardMarkup()
                # Recent Telegram Bot API supports inline button style: primary, success, danger.
                markup.add(types.InlineKeyboardButton('Watch Video',url=item['url'],style='success'))
                sent=bot.send_photo(ch,item['file_id'],caption=item['caption'] or None,reply_markup=markup)
                db.published(item['id'],sent.message_id)
                remaining=db.counts()['pending']; notify(f'✅ <b>Post Published Successfully</b>\nRemaining Items: <b>{remaining}</b>')
                if remaining: schedule()
                else: db.put('next_at','')
            except Exception as e:
                log.exception('Post failed'); db.put('next_at',(datetime.now(TZ)+timedelta(minutes=5)).isoformat()); notify(f'❌ <b>Post Failed</b>\nCheck channel permissions and bot API/library compatibility.\n<code>{str(e)[:350]}</code>')
            finally: publish_lock.release()
        except Exception: log.exception('Scheduler error')
        time.sleep(2)

def backup_worker():
    day=None
    while True:
        now=datetime.now(TZ)
        if (now.hour,now.minute)==(config.AUTO_BACKUP_HOUR,config.AUTO_BACKUP_MINUTE) and day!=now.date():
            try:
                p=db.backup()
                for uid in db.admins():
                    try:
                        with open(p,'rb') as f: bot.send_document(uid,f,caption='🌙 Automatic daily backup (IST)')
                    except Exception: log.exception('Backup send failed')
                day=now.date()
            except Exception: log.exception('Automatic backup failed')
        time.sleep(20)

if __name__=='__main__':
    db.init()
    if not db.admins(): raise RuntimeError('Add at least one Telegram numeric ID to config.py -> ADMIN_IDS.')
    threading.Thread(target=scheduler,daemon=True).start()
    threading.Thread(target=backup_worker,daemon=True).start()
    log.info('Auto Poster started')
    bot.infinity_polling(skip_pending=True,timeout=30,long_polling_timeout=30)
