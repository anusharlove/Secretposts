import logging, re, threading, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import telebot
from telebot import types
import config, storage as db

if not config.BOT_TOKEN:
    raise RuntimeError('BOT_TOKEN .env file me set karo. .env.example check karo.')
bot=telebot.TeleBot(config.BOT_TOKEN, threaded=True)
TZ=ZoneInfo(config.TIMEZONE)
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s',handlers=[logging.FileHandler(config.LOG_PATH,encoding='utf-8'),logging.StreamHandler()])
log=logging.getLogger('auto-poster')
sessions={}; recovery_waiting=set(); lock=threading.RLock(); publish_lock=threading.Lock()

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
def start_batch(chat,uid):
    with lock:
        if uid in sessions: bot.send_message(chat,'⚠️ A batch is already active. Finish it first.'); return
        sessions[uid]={'chat':chat,'added':0,'failed':0}
    k=types.InlineKeyboardMarkup(); k.add(types.InlineKeyboardButton('✅ Finish Upload',callback_data='finish'))
    bot.send_message(chat,f'📤 <b>Bulk Upload Mode ON</b>\n\nForward photos with their URL in the same photo caption.\nMaximum: <b>{config.MAX_ITEMS_PER_BATCH} items per batch</b>.\nThe URL will be moved to a <b>Watch Video</b> button.\n\nPress Finish Upload when done. The batch also closes automatically at 100 items.',parse_mode='HTML',reply_markup=k)
def finish(uid):
    with lock: s=sessions.pop(uid,None)
    if not s: return
    c=db.counts(); k=types.InlineKeyboardMarkup(); k.add(types.InlineKeyboardButton('📤 Start New Bulk Upload',callback_data='newbatch'))
    bot.send_message(s['chat'],f'✅ <b>Bulk Upload Completed</b>\n\nAdded: <b>{s["added"]}</b>\nSkipped: <b>{s["failed"]}</b>\nPending Queue: <b>{c["pending"]}</b>\n\nUpload mode is OFF. Start another batch below when needed.',parse_mode='HTML',reply_markup=k)

@bot.message_handler(commands=['start'])
def start(m):
    if deny(m): return
    bot.send_message(m.chat.id,'👋 <b>Auto Poster Admin Panel</b>\nSelect an option below.',parse_mode='HTML',reply_markup=menu())

@bot.message_handler(func=lambda m:m.text=='📤 Bulk Upload')
def bulk(m):
    if not deny(m): start_batch(m.chat.id,m.from_user.id)

@bot.callback_query_handler(func=lambda c:c.data in ('finish','newbatch','backup','restore','interval15','interval30','interval60','custom_interval','admins','addadmin','info'))
def callback(c):
    if not is_admin(c.from_user.id): bot.answer_callback_query(c.id,'Unauthorized',show_alert=True); return
    if c.data=='finish': bot.answer_callback_query(c.id); finish(c.from_user.id)
    elif c.data=='newbatch': bot.answer_callback_query(c.id); start_batch(c.message.chat.id,c.from_user.id)
    elif c.data=='backup':
        bot.answer_callback_query(c.id)
        try:
            p=db.backup()
            with open(p,'rb') as f: bot.send_document(c.message.chat.id,f,caption='✅ Backup created successfully.')
        except Exception as e: bot.send_message(c.message.chat.id,f'❌ Backup failed: {e}')
    elif c.data=='restore':
        bot.answer_callback_query(c.id)
        recovery_waiting.add(c.from_user.id)
        bot.send_message(c.message.chat.id,'♻️ Apni previously created backup JSON file yahan upload karo. Recovery sirf valid Auto Poster backup JSON se hogi. Current data replace ho jayega.')
    elif c.data=='custom_interval':
        bot.answer_callback_query(c.id)
        msg=bot.send_message(c.message.chat.id,'Custom posting interval minutes me bhejo (1–1440). Example: 1, 2, 3.')
        bot.register_next_step_handler(msg,custom_interval)
    elif c.data.startswith('interval'):
        mins=int(c.data.replace('interval','')); db.put('interval',mins); schedule(mins); bot.answer_callback_query(c.id,'Interval updated'); bot.send_message(c.message.chat.id,f'✅ Interval {mins} minutes set ho gaya. New countdown started.',reply_markup=menu())
    elif c.data=='admins':
        bot.answer_callback_query(c.id); ids=sorted(db.admins()); k=types.InlineKeyboardMarkup(); k.add(types.InlineKeyboardButton('➕ Add Admin',callback_data='addadmin'))
        for x in ids: k.add(types.InlineKeyboardButton(f'➖ Remove {x}',callback_data=f'remove:{x}'))
        bot.send_message(c.message.chat.id,'👥 <b>Admin IDs</b>\n'+'\n'.join(f'<code>{x}</code>' for x in ids),parse_mode='HTML',reply_markup=k)
    elif c.data=='addadmin':
        bot.answer_callback_query(c.id); msg=bot.send_message(c.message.chat.id,'Send the new admin numeric Telegram user ID.'); bot.register_next_step_handler(msg,add_admin_step)
    elif c.data=='info':
        bot.answer_callback_query(c.id); x=db.counts(); bot.send_message(c.message.chat.id,f'Bot version: 2.1\nAdmins: {len(db.admins())}\nPending: {x["pending"]}\nPublished: {x["published"]}')

@bot.callback_query_handler(func=lambda c:c.data.startswith('remove:'))
def remove_admin_cb(c):
    if not is_admin(c.from_user.id): bot.answer_callback_query(c.id,'Unauthorized',show_alert=True); return
    uid=int(c.data.split(':')[1])
    if uid==c.from_user.id: bot.answer_callback_query(c.id,'You cannot remove yourself.',show_alert=True); return
    db.remove_admin(uid); bot.answer_callback_query(c.id,'Admin removed'); bot.send_message(c.message.chat.id,f'✅ Admin {uid} removed.',reply_markup=menu())

def custom_interval(m):
    if deny(m): return
    try:
        n=int((m.text or '').strip())
        if not 1 <= n <= 1440: raise ValueError
    except (TypeError, ValueError):
        msg=bot.reply_to(m,'⚠️ Valid whole number bhejo: 1 se 1440 minutes. Try again.')
        bot.register_next_step_handler(msg,custom_interval)
        return
    db.put('interval',n); schedule(n)
    bot.reply_to(m,f'✅ Custom interval {n} minute(s) set ho gaya. New countdown started.',reply_markup=menu())
def add_admin_step(m):
    if deny(m): return
    try: uid=int(m.text.strip()); assert uid>0
    except Exception: bot.reply_to(m,'Send a valid positive numeric Telegram ID.'); return
    db.add_admin(uid); bot.reply_to(m,f'✅ Admin <code>{uid}</code> added.',parse_mode='HTML',reply_markup=menu())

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
    uid=m.from_user.id
    if not is_admin(uid): return
    with lock: s=sessions.get(uid)
    if not s: bot.reply_to(m,'Bulk Upload is OFF. Press 📤 Bulk Upload first.',reply_markup=menu()); return
    if s['added']+s['failed']>=config.MAX_ITEMS_PER_BATCH: finish(uid); return
    url=get_url(m)
    if not url:
        s['failed']+=1; bot.reply_to(m,'⚠️ URL not found in this photo caption. Item skipped.')
    else:
        try: db.add(m.photo[-1].file_id,url,(m.caption or '').replace(url,'').strip()[:1024]); s['added']+=1
        except Exception: log.exception('Queue save failed'); s['failed']+=1
    if s['added']+s['failed']>=config.MAX_ITEMS_PER_BATCH: finish(uid)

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

@bot.message_handler(func=lambda m:m.text=='⚙️ Settings')
def settings(m):
    if deny(m): return
    k=types.InlineKeyboardMarkup(); k.add(types.InlineKeyboardButton('👥 Manage Admins',callback_data='admins')); k.add(types.InlineKeyboardButton('⏱ Posting Interval',callback_data='interval30')); k.add(types.InlineKeyboardButton('15 min',callback_data='interval15'),types.InlineKeyboardButton('30 min',callback_data='interval30'),types.InlineKeyboardButton('60 min',callback_data='interval60')); k.add(types.InlineKeyboardButton('Custom Interval',callback_data='custom_interval')); k.add(types.InlineKeyboardButton('ℹ️ Bot Information',callback_data='info'))
    bot.send_message(m.chat.id,'⚙️ <b>Settings</b>\nManage admins, posting interval and bot information.',parse_mode='HTML',reply_markup=k)

@bot.message_handler(func=lambda m:m.text=='ℹ️ Help')
def help_msg(m):
    if deny(m): return
    bot.send_message(m.chat.id,'📘 <b>How to use</b>\n1. Press Bulk Upload.\n2. Forward each photo with its URL in the same caption.\n3. Press Finish Upload, or batch auto-closes at 100 items.\n4. Posts publish with a Watch Video button.\n5. Change interval in Settings.',parse_mode='HTML',reply_markup=menu())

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
