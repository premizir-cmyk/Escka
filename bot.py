import os
import re
import json
import time
import html
import zipfile
import threading
import urllib.parse
from datetime import datetime, timedelta, timezone

import telebot
from telebot import types

try:
    import fcntl          # Linux: блокировка между несколькими запущенными копиями бота
except ImportError:
    fcntl = None

# ============================================================
#                       НАСТРОЙКИ
# ============================================================
# Токен берётся из переменной окружения BOT_TOKEN (задаётся в панели хостинга).
# Прямо в код токен НЕ вставляй и на GitHub его не выкладывай.
TOKEN = os.getenv('BOT_TOKEN') or 'PUT_NEW_TOKEN_HERE'

BRAND = 'AVENOR'
BRAND_FANCY = '☃️ 𝐀𝐕𝐄𝐍𝐎𝐑 ✧ 𝟐𝟎𝟐𝟕 ❄️'

CHANNELS = ['@avenor_public']                    # бот должен быть админом канала
CHANNEL_URL = 'https://t.me/avenor_public'
HOWTO_URL = 'https://t.me/avenor_nachalo'        # кнопка «Как начать работу» (всегда на посте)

SUPPORT_USERNAME = '@EshKa_bang'                 # контакт поддержки (из описания канала)
DEV_USERNAME = '@premizir'                       # подпись на закрытом посте

OWNER_ID = [685268569, 7605961809]               # владельцы: без лимитов

DEFAULT_DAILY_LIMIT = 2                          # постов в день по умолчанию для админа
TEMPLATES_MAX = 10

# Площадки на шаге 1 (название -> эмодзи на кнопке). Есть ещё кнопка «Написать вручную».
PLATFORMS = {
    'Google Карты': '🗺',
    'Яндекс Карты': '🗺',
    'Яндекс Браузер': '🌐',
    'Яндекс Плюс': '➕',
    'Услуги Харент': '🛠',
}
PLATFORM_LIST = list(PLATFORMS.keys())
DAILY_PLATFORMS_TEXT = 'Google Карты'            # строка «Ежедневные площадки» в меню

# Сетка времени
WORK_START_MIN = 7 * 60                          # 07:00
WORK_END_MIN = 23 * 60 + 45                      # 23:45
SLOT_STEP_MINUTES = 15
MAX_AHEAD_MINUTES = 90                           # бронь максимум на 1 ч 30 мин вперёд
PLATFORM_COOLDOWN_SECONDS = 40 * 60              # пауза между постами одной площадки

AUTO_CLOSE_TIME = 3600                           # пост закрывается через 1 час
REMINDER_BEFORE_SECONDS = 600                    # напоминание за 10 минут
MISSED_GRACE_SECONDS = 600                       # пропущенную бронь публикуем, если опоздали до 10 мин

# Сообщения в канал при остановке и возобновлении публикаций (время МСК)
SLEEP_NOTICE_HOUR = 0        # 00:00 — «публикации приостановлены»
WAKE_NOTICE_HOUR = 7         # 07:00 — «снеговик вышел раздавать задания»
SLEEP_NOTICE_TEXT = (
    "🌙 <b>Публикации приостановлены</b>\n\n"
    "До 07:00 по МСК новых заданий не будет. Спокойной ночи! ❄️"
)
WAKE_NOTICE_TEXT = (
    "☀️ <b>Доброе утро!</b>\n\n"
    "☃️ Снеговик вышел из дома, чтобы раздавать вам задания!\n"
    "🎁 Публикации снова открыты — выбирайте время и берите задания. 🎄"
)

MSK = timezone(timedelta(hours=3))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BANNER_PATH = os.path.join(BASE_DIR, 'banner.png')   # картинка меню; если файла нет — меню текстом

# Папка с данными (брони, доступы, шаблоны). Можно задать переменной DATA_DIR.
DATA_DIR = os.getenv('DATA_DIR') or ('/app/data' if os.path.isdir('/app/data') else os.path.join(BASE_DIR, 'data'))
os.makedirs(DATA_DIR, exist_ok=True)

bot = telebot.TeleBot(TOKEN, threaded=True, num_threads=16)

DB_FILE = os.path.join(DATA_DIR, 'users.json')
PLATFORM_HISTORY_FILE = os.path.join(DATA_DIR, 'platform_history.json')
HISTORY_FILE = os.path.join(DATA_DIR, 'history.json')
POSTS_FILE = os.path.join(DATA_DIR, 'active_posts.json')
SCHEDULED_FILE = os.path.join(DATA_DIR, 'scheduled_posts.json')
BAN_FILE = os.path.join(DATA_DIR, 'blacklist.json')
SLOT_COUNTER_FILE = os.path.join(DATA_DIR, 'slot_counter.json')
TEMPLATES_FILE = os.path.join(DATA_DIR, 'templates.json')
DAILY_FILE = os.path.join(DATA_DIR, 'daily.json')
STATS_FILE = os.path.join(DATA_DIR, 'stats.json')
USERNAMES_FILE = os.path.join(DATA_DIR, 'usernames.json')
NOTICES_FILE = os.path.join(DATA_DIR, 'notices.json')

file_lock = threading.Lock()
booking_lock = threading.RLock()
posts_lock = threading.RLock()
misc_lock = threading.RLock()

flow = {}          # состояния диалогов: user_id -> dict
spam_seen = set()  # (user_id, message_id)

ADMIN_HELP = (
    "🛠 <b>КОМАНДЫ ВЛАДЕЛЬЦА:</b>\n\n"
    "Основное управление — кнопка «🛠 Админы» в меню.\n\n"
    "🎁 <code>/give ID ДНИ [ПОСТОВ_В_ДЕНЬ]</code> — выдать админку\n"
    "📦 <code>/reserve ID N</code> — резервные посты\n"
    "🔴 <code>/del ID</code> — забрать админку\n"
    "⛔ <code>/ban ID</code> / <code>/unban ID</code>\n"
    "👤 <code>/user ID</code> — карточка\n"
    "📊 <code>/stats</code> — статистика\n"
    "📢 <code>/broadcast ТЕКСТ</code> — рассылка админам\n"
    "📜 <code>/history</code> — последние публикации\n"
    "📦 <code>/backup</code> — бэкап .zip"
)


# ============================================================
#                       ХЕЛПЕРЫ
# ============================================================
def esc(text):
    return html.escape(str(text), quote=False)


def btn(text, callback_data=None, url=None, style=None):
    """Кнопка. style ('primary'/'success'/'danger') применится, если библиотека это поддерживает."""
    kw = {}
    if callback_data:
        kw['callback_data'] = callback_data
    if url:
        kw['url'] = url
    if style:
        try:
            return types.InlineKeyboardButton(text, style=style, **kw)
        except TypeError:
            pass
    return types.InlineKeyboardButton(text, **kw)


def answer(call, text=None, alert=False):
    try:
        if text:
            bot.answer_callback_query(call.id, text, show_alert=alert)
        else:
            bot.answer_callback_query(call.id)
    except Exception:
        pass


def notify_user(user_id, text, reply_markup=None):
    try:
        return bot.send_message(int(user_id), text, parse_mode="HTML", reply_markup=reply_markup)
    except Exception as e:
        print(f"[LOG] Не удалось написать {user_id}: {e}", flush=True)
        return None


def cid(ch):
    s = str(ch)
    return int(s) if s.lstrip('-').isdigit() else s


def is_owner(user_id):
    try:
        return int(user_id) in OWNER_ID
    except (TypeError, ValueError):
        return False


def now_msk():
    return datetime.now(MSK)


def fmt_hm(ts):
    return datetime.fromtimestamp(float(ts), MSK).strftime('%H:%M')


def fmt_dt(ts):
    return datetime.fromtimestamp(float(ts), MSK).strftime('%d.%m в %H:%M МСК')


def fmt_left(sec):
    d, r = divmod(int(sec), 86400)
    h, r = divmod(r, 3600)
    return f"{d} дн. {h} ч. {r // 60} мин."


def posts_word(n):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return "пост"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "поста"
    return "постов"


def normalize_platform_name(text):
    return " ".join(str(text).split()).capitalize()


def parse_int(text, minimum=1):
    t = re.sub(r'(?i)(₽|руб\.?|р\.?)\s*$', '', str(text).strip()).strip()
    if t.isdigit() and int(t) >= minimum:
        return int(t)
    return None


# ============================================================
#                       ХРАНИЛИЩЕ
# ============================================================
def _default_for(filename):
    return [] if filename.endswith(('history.json', 'blacklist.json', 'platform_history.json')) else {}


def load_data(filename):
    with file_lock:
        if not os.path.exists(filename):
            return _default_for(filename)
        try:
            with open(filename, 'r', encoding='utf-8') as f:
                return json.load(f)
        except json.JSONDecodeError as e:
            print(f"[LOG] {filename} повреждён: {e}. Копия .corrupt", flush=True)
            try:
                os.replace(filename, filename + '.corrupt')
            except Exception:
                pass
        except Exception as e:
            print(f"[LOG] Ошибка чтения {filename}: {e}", flush=True)
        return _default_for(filename)


def save_data(filename, data):
    with file_lock:
        tmp = filename + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, filename)
        except Exception as e:
            print(f"[LOG] Ошибка сохранения {filename}: {e}", flush=True)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass


def load_dict(filename):
    d = load_data(filename)
    return d if isinstance(d, dict) else {}


def get_next_slot_id():
    with booking_lock:
        c = load_dict(SLOT_COUNTER_FILE)
        cur = c.get("count", 1000) + 1
        c["count"] = cur
        save_data(SLOT_COUNTER_FILE, c)
        return cur


def is_banned(user_id):
    bl = load_data(BAN_FILE)
    return str(user_id) in [str(x) for x in bl]


username_cache = load_dict(USERNAMES_FILE)


def remember_user(user):
    if not user:
        return
    uid, name = str(user.id), user.username or ""
    with misc_lock:
        if username_cache.get(uid) != name:
            username_cache[uid] = name
            save_data(USERNAMES_FILE, username_cache)


def cached_name(uid):
    n = username_cache.get(str(uid))
    return f"@{n}" if n else f"ID {uid}"


def get_username(uid):
    uid = str(uid)
    name = username_cache.get(uid)
    if not name:
        try:
            name = bot.get_chat(int(uid)).username or ""
            with misc_lock:
                username_cache[uid] = name
                save_data(USERNAMES_FILE, username_cache)
        except Exception:
            name = ""
    return f"@{name}" if name else "без username"


# ============================================================
#                  ДОСТУП И ЛИМИТЫ
# ============================================================
def get_user(uid):
    d = load_dict(DB_FILE).get(str(uid))
    return d if isinstance(d, dict) else {}


def days_left_seconds(uid):
    exp = get_user(uid).get('expire', 0)
    return max(0, int(exp - time.time())) if exp and exp > 0 else 0


def reserve_posts(uid):
    return int(get_user(uid).get('posts', 0))


def user_daily_limit(uid):
    d = get_user(uid).get('daily')
    return int(d) if d else DEFAULT_DAILY_LIMIT


def update_user(uid, **fields):
    with misc_lock:
        users = load_dict(DB_FILE)
        e = users.get(str(uid))
        if not isinstance(e, dict):
            e = {"expire": 0, "posts": 0, "daily": DEFAULT_DAILY_LIMIT}
        e.update(fields)
        users[str(uid)] = e
        save_data(DB_FILE, users)
        return e


def adjust_reserve(uid, delta):
    with misc_lock:
        users = load_dict(DB_FILE)
        e = users.get(str(uid))
        if not isinstance(e, dict):
            e = {"expire": 0, "posts": 0, "daily": DEFAULT_DAILY_LIMIT}
        e["posts"] = max(0, int(e.get("posts", 0)) + delta)
        users[str(uid)] = e
        save_data(DB_FILE, users)


def today_str():
    return now_msk().strftime('%Y-%m-%d')


def daily_published(uid):
    e = load_dict(DAILY_FILE).get(str(uid))
    return int(e.get('n', 0)) if isinstance(e, dict) and e.get('d') == today_str() else 0


def daily_inc(uid):
    with misc_lock:
        data = load_dict(DAILY_FILE)
        e = data.get(str(uid))
        if not isinstance(e, dict) or e.get('d') != today_str():
            e = {'d': today_str(), 'n': 0}
        e['n'] += 1
        data[str(uid)] = e
        save_data(DAILY_FILE, data)


def queued_count(uid, only_daily=False):
    n = 0
    for info in load_dict(SCHEDULED_FILE).values():
        if info.get('user_id') == uid and not (only_daily and info.get('credit')):
            n += 1
    return n


def daily_left(uid):
    if is_owner(uid):
        return 10 ** 6
    return max(0, user_daily_limit(uid) - daily_published(uid) - queued_count(uid, only_daily=True))


def has_access(uid):
    return is_owner(uid) or days_left_seconds(uid) > 0 or reserve_posts(uid) > 0


def plan_booking_cost(uid):
    """'free' — в рамках суточного лимита, 'reserve' — спишем резервный пост, None — нельзя."""
    if is_owner(uid):
        return 'free'
    if days_left_seconds(uid) > 0 and daily_left(uid) > 0:
        return 'free'
    if reserve_posts(uid) > 0:
        return 'reserve'
    return None


def no_access_text(uid):
    return (f"⛔ У вас нет активной админки. Ваш ID: <code>{uid}</code>\n"
            f"Напишите {SUPPORT_USERNAME}, чтобы получить доступ.")


def limit_text(uid):
    return (f"🎅 Лимит на сегодня исчерпан: {user_daily_limit(uid)} {posts_word(user_daily_limit(uid))} в сутки. "
            "Новые публикации откроются завтра по МСК.")


def check_channel_subscription(user_id):
    if is_owner(user_id):
        return True
    for ch in CHANNELS:
        try:
            m = bot.get_chat_member(cid(ch), user_id)
            if m.status not in ('creator', 'administrator', 'member'):
                return False
        except Exception as e:
            print(f"[LOG] Проверка подписки {ch} не удалась (бот админ канала?): {e}", flush=True)
    return True


def save_to_history(user_id, username, text, platform, payment):
    h = load_data(HISTORY_FILE)
    if not isinstance(h, list):
        h = []
    h.append({"timestamp": now_msk().strftime("%d.%m.%Y %H:%M"), "ts": time.time(), "user_id": user_id,
              "username": username or "Без username", "platform": platform, "payment": payment, "text": text})
    save_data(HISTORY_FILE, h[-300:])


def update_stats(user_id, username, platform):
    with misc_lock:
        s = load_dict(STATS_FILE)
        s.setdefault("platforms", {})
        s.setdefault("users", {})
        p = normalize_platform_name(platform)
        s["platforms"][p] = s["platforms"].get(p, 0) + 1
        u = s["users"].setdefault(str(user_id), {"count": 0, "username": ""})
        u["count"] += 1
        if username:
            u["username"] = username
        save_data(STATS_FILE, s)


# ============================================================
#                     ПОСТ В КАНАЛЕ
# ============================================================
def build_shift_text(platform, payment, desc_html):
    text = (
        "🎄 <b>НОВОЕ ЗАДАНИЕ</b>\n\n"
        f"🗺 <b>{esc(platform)}</b>\n\n"
        f"🎁 <b>Оплата:</b> {esc(payment)} ₽"
    )
    if desc_html:
        text += f"\n\n📝 <b>Описание:</b>\n<blockquote>{desc_html}</blockquote>"
    text += "\n\n❄️ <i>Выполняй задания и получай оплату!</i>"
    return text


def build_direct_url(username, user_id, platform, payment):
    msg = f"Здравствуйте! Хочу взять задание: {platform} за {payment} руб!"
    return f"https://t.me/{username}?text={urllib.parse.quote(msg)}" if username else f"tg://user?id={user_id}"


def publish_shift(user_id, username, final_text, platform, payment, target_channels):
    url = build_direct_url(username, user_id, platform, payment)
    ids = {}
    for ch in target_channels:
        kb = types.InlineKeyboardMarkup(row_width=1)
        kb.add(btn("🎅 Откликнуться", url=url),
               btn("❄️ У меня спам-блок", callback_data=f"spam_{user_id}"),
               btn("🎁 Как начать работу", url=HOWTO_URL))
        msg = bot.send_message(cid(ch), final_text, parse_mode="HTML", reply_markup=kb)
        ids[str(ch)] = msg.message_id
    return ids


def register_active_post(slot_num, user_id, message_ids, platform, payment, confirm_msg_id=None):
    with posts_lock:
        posts = load_dict(POSTS_FILE)
        entry = {"user_id": user_id, "created_at": time.time(), "message_ids": message_ids,
                 "platform": platform, "payment": payment, "slot_num": f"ЗАДАНИЕ-{slot_num}"}
        if confirm_msg_id:
            entry["confirm_msg_id"] = confirm_msg_id
        posts[str(slot_num)] = entry
        save_data(POSTS_FILE, posts)


def close_posts_in_channels(message_ids):
    card = (
        "🔒 <b>Задание закрыто!</b>\n"
        "━━━━━❄️━━━━━\n"
        "🎄 <b>Следующее задание уже на подходе — включи уведомления в канале, чтобы не пропустить.</b>\n"
        f"🤖 <i>Хотите такого же бота в свой канал? Пишите разработчику:</i> {DEV_USERNAME}"
    )
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("🎁 Как начать работу", url=HOWTO_URL))   # кнопка обучения остаётся и на закрытом посте
    for ch, mid in message_ids.items():
        try:
            bot.edit_message_text(card, chat_id=cid(ch), message_id=int(mid), parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            print(f"[LOG] Не удалось закрыть {mid} в {ch}: {e}", flush=True)
            try:
                bot.delete_message(cid(ch), int(mid))
                bot.send_message(cid(ch), card, parse_mode="HTML", reply_markup=kb)
            except Exception as e2:
                print(f"[LOG] Критическая ошибка закрытия в {ch}: {e2}", flush=True)


# ============================================================
#              БРОНИ, СЛОТЫ, ПАУЗА ПЛОЩАДКИ
# ============================================================
def load_platform_history():
    h = load_data(PLATFORM_HISTORY_FILE)
    if not isinstance(h, list):
        h = []
    cutoff = time.time() - 6 * 3600
    return [x for x in h if isinstance(x, dict) and x.get("ts", 0) > cutoff]


def find_platform_conflict(norm_platform, slot_ts, history):
    conflict = None
    for h in history:
        if h.get("platform") == norm_platform and abs(h.get("ts", 0) - slot_ts) < PLATFORM_COOLDOWN_SECONDS:
            if conflict is None or h["ts"] > conflict:
                conflict = h["ts"]
    return conflict


def in_work_hours(dt):
    m = dt.hour * 60 + dt.minute
    return WORK_START_MIN <= m <= WORK_END_MIN


def validate_slot(platform, slot_ts, scheduled, history):
    """Возвращает (ok, code, extra)."""
    now_ts = time.time()
    if slot_ts <= now_ts:
        return False, 'past', None
    if not in_work_hours(datetime.fromtimestamp(slot_ts, MSK)):
        return False, 'hours', None
    if slot_ts > now_ts + MAX_AHEAD_MINUTES * 60 + 60:
        return False, 'too_far', None
    key = str(int(slot_ts))
    if key in scheduled:
        return False, 'busy', scheduled[key].get("platform", "")
    conflict = find_platform_conflict(normalize_platform_name(platform), slot_ts, history)
    if conflict is not None:
        return False, 'platform', conflict
    return True, 'ok', None


def slot_error_text(code, extra, platform, slot_ts=None):
    minutes = PLATFORM_COOLDOWN_SECONDS // 60
    if code == 'busy':
        return "❌ Это время уже занято другим постом."
    if code == 'platform':
        name = str(platform)[:40]
        free_from = fmt_hm(extra + PLATFORM_COOLDOWN_SECONDS)
        if slot_ts is not None and slot_ts < extra:
            free_until = fmt_hm(extra - PLATFORM_COOLDOWN_SECONDS)
            return (f"⏳ Пауза: {name} уже стоит в сетке на {fmt_hm(extra)}. Между постами одной площадки "
                    f"минимум {minutes} мин. Выберите время не позже {free_until} или с {free_from}.")
        return f"⏳ Пауза: {name} уже стоит в сетке на {fmt_hm(extra)}. Следующий пост — с {free_from}."
    if code == 'past':
        return "⌛ Это время уже прошло. Выберите другое."
    if code == 'hours':
        return "🌙 Публикации идут с 07:00 до 23:45 по МСК."
    if code == 'too_far':
        return "⏳ Бронь доступна максимум на 1 ч 30 мин вперёд."
    if code == 'limit':
        return "🎅 Лимит публикаций исчерпан."
    return "⚠️ Это время недоступно."


class process_lock:
    """Блокировка файлом: работает и между потоками, и между двумя запущенными копиями бота
    (если они смотрят в одну папку данных)."""
    def __enter__(self):
        self.f = None
        if fcntl:
            try:
                self.f = open(os.path.join(DATA_DIR, '.bookings.lock'), 'w')
                fcntl.flock(self.f, fcntl.LOCK_EX)
            except Exception:
                self.f = None
        return self

    def __exit__(self, *a):
        if self.f:
            try:
                fcntl.flock(self.f, fcntl.LOCK_UN)
                self.f.close()
            except Exception:
                pass


def claim_booking(ts_str):
    """Атомарно забирает бронь на публикацию. Вернёт None, если её уже забрал другой поток или копия бота."""
    with booking_lock, process_lock():
        sched = load_dict(SCHEDULED_FILE)
        info = sched.pop(ts_str, None)
        if info is not None:
            save_data(SCHEDULED_FILE, sched)
        return info


def release_booking_effects(ts_str, info):
    """Снимает паузу площадки и возвращает резервный пост (при отмене или неудачной публикации)."""
    with booking_lock:
        hist = load_platform_history()
        slot_ts = float(ts_str)
        new = [h for h in hist if not (abs(h.get("ts", 0) - slot_ts) < 1 and h.get("user_id") == info.get("user_id"))]
        if len(new) != len(hist):
            save_data(PLATFORM_HISTORY_FILE, new)
        if info.get('credit'):
            adjust_reserve(info['user_id'], +1)


def remove_booking(ts_str, drop_history=True):
    """drop_history=True — отмена: снимаем паузу площадки и возвращаем резервный пост."""
    with booking_lock:
        sched = load_dict(SCHEDULED_FILE)
        info = sched.pop(ts_str, None)
        if info is not None:
            save_data(SCHEDULED_FILE, sched)
            if drop_history:
                hist = load_platform_history()
                slot_ts = float(ts_str)
                new = [h for h in hist if not (abs(h.get("ts", 0) - slot_ts) < 1 and h.get("user_id") == info.get("user_id"))]
                if len(new) != len(hist):
                    save_data(PLATFORM_HISTORY_FILE, new)
                if info.get('credit'):
                    adjust_reserve(info['user_id'], +1)
        return info


def update_booking(ts_str, **fields):
    with booking_lock:
        sched = load_dict(SCHEDULED_FILE)
        if ts_str in sched:
            sched[ts_str].update(fields)
            save_data(SCHEDULED_FILE, sched)


def try_book(uid, username, d, slot_ts):
    """Проверка и запись брони под одним замком. Возвращает (ok, code, extra)."""
    with booking_lock:
        sched = load_dict(SCHEDULED_FILE)
        history = load_platform_history()
        ok, code, extra = validate_slot(d['platform'], slot_ts, sched, history)
        if not ok:
            return False, code, extra
        cost = plan_booking_cost(uid)
        if cost is None:
            return False, 'limit', None
        if cost == 'reserve':
            adjust_reserve(uid, -1)
        slot_num = get_next_slot_id()
        now_ts = time.time()
        sched[str(int(slot_ts))] = {
            "user_id": uid, "username": username,
            "final_text": build_shift_text(d['platform'], d['payment'], d.get('desc', '')),
            "slot_num": slot_num, "platform": d['platform'], "payment": d['payment'],
            "created_at": now_ts, "credit": cost == 'reserve',
            "reminded": (slot_ts - now_ts) <= REMINDER_BEFORE_SECONDS,
        }
        save_data(SCHEDULED_FILE, sched)
        history.append({"platform": normalize_platform_name(d['platform']), "ts": float(int(slot_ts)), "user_id": uid})
        save_data(PLATFORM_HISTORY_FILE, history)
        return True, 'ok', slot_num


# ============================================================
#                       ЭКРАНЫ
# ============================================================
def main_kb(uid):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(btn("🎄 Создать набор", "create", style='primary'))
    kb.add(btn("🎁 Мои публикации", "my_pubs"), btn("🏷 Шаблоны", "tpl_menu"))
    kb.add(btn("❄️ Расписание", "schedule"), btn("🎅 Моя админка", "my_admin"))
    kb.add(btn("ℹ️ Информация", "info"))
    if is_owner(uid):
        kb.add(btn("🛠 Админы", "adm_list"))
    return kb


def back_kb(data="main_menu", text="⬅️ В меню"):
    kb = types.InlineKeyboardMarkup()
    kb.add(btn(text, data))
    return kb


def cancel_kb():
    kb = types.InlineKeyboardMarkup()
    kb.add(btn("❌ Отмена", "cancel_flow"))
    return kb


def main_text(uid):
    if is_owner(uid):
        status = "👑 Вы владелец — без ограничений."
        pack = "Лимит: <b>без ограничений</b>."
    else:
        left = days_left_seconds(uid)
        lim = user_daily_limit(uid)
        status = f"📅 Админка активна: <b>{fmt_left(left)}</b>" if left > 0 else "📅 Админка <b>не активна</b>"
        pack = (f"Лимит: <b>{lim} {posts_word(lim)} в сутки</b> суммарно.\n"
                f"Осталось сегодня: <b>{daily_left(uid) if left > 0 else 0}</b> · в очереди: <b>{queued_count(uid)}</b>\n"
                f"Резерв постов: <b>{reserve_posts(uid)}</b>")
    return (
        f"☃️ <b>{BRAND} ADMIN</b>\n\n"
        f"{status}\n\n"
        "Создавайте наборы, сохраняйте шаблоны и выбирайте свободное время публикации.\n\n"
        "🎁 <b>Пакет публикаций</b>\n"
        f"{pack}\n"
        f"Ежедневные площадки: {esc(DAILY_PLATFORMS_TEXT)}.\n"
        "<i>Подробности — «Моя админка».</i>"
    )


_banner_file_id = None


def send_main(chat_id, uid):
    global _banner_file_id
    text, kb = main_text(uid), main_kb(uid)
    try:
        if _banner_file_id:
            bot.send_photo(chat_id, _banner_file_id, caption=text, parse_mode="HTML", reply_markup=kb)
            return
        if os.path.exists(BANNER_PATH):
            with open(BANNER_PATH, 'rb') as f:
                m = bot.send_photo(chat_id, f, caption=text, parse_mode="HTML", reply_markup=kb)
            _banner_file_id = m.photo[-1].file_id
            return
    except Exception as e:
        print(f"[LOG] Баннер не отправился, шлю текстом: {e}", flush=True)
    bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)


def show_main(call):
    m, uid = call.message, call.from_user.id
    if m.content_type == 'photo':
        try:
            bot.edit_message_caption(caption=main_text(uid), chat_id=m.chat.id, message_id=m.message_id,
                                     parse_mode="HTML", reply_markup=main_kb(uid))
            return
        except Exception as e:
            if 'not modified' in str(e):
                return
    try:
        bot.delete_message(m.chat.id, m.message_id)
    except Exception:
        pass
    send_main(m.chat.id, uid)


def show(call, text, markup=None):
    """Показать экран на месте текущего сообщения (баннер заменяется текстом)."""
    m = call.message
    if m.content_type == 'photo':
        try:
            bot.delete_message(m.chat.id, m.message_id)
        except Exception:
            pass
        bot.send_message(m.chat.id, text, parse_mode="HTML", reply_markup=markup)
        return
    try:
        bot.edit_message_text(text, chat_id=m.chat.id, message_id=m.message_id, parse_mode="HTML", reply_markup=markup)
    except Exception as e:
        if 'not modified' not in str(e):
            bot.send_message(m.chat.id, text, parse_mode="HTML", reply_markup=markup)


def render(ctx, text, markup=None):
    """ctx — callback (правим сообщение) или message (шлём новое)."""
    if hasattr(ctx, 'data'):
        show(ctx, text, markup)
    else:
        bot.send_message(ctx.chat.id, text, parse_mode="HTML", reply_markup=markup)


# ---------- мастер: шаги 1-2 ----------
def head(d, n):
    if d.get('mode') in ('tpl_add', 'tpl_edit'):
        return f"🏷 <b>Шаблон · шаг {n}/3</b>"
    return f"🎄 <b>Шаг {n}/4</b>"


def platforms_screen(d):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(*[btn(f"{PLATFORMS[p]} {p}", f"plat_{i}") for i, p in enumerate(PLATFORM_LIST)])
    kb.add(btn("✍️ Написать вручную", "plat_manual"))
    kb.add(btn("❌ Отмена", "cancel_flow"))
    return f"{head(d, 1)} · Площадка и цена\n\nВыберите площадку:", kb


def price_screen(d):
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("⬅️ Другая площадка", "back_plat"), btn("❌ Отмена", "cancel_flow"))
    return (f"{head(d, 1)} · Цена\nПлощадка: <b>{esc(d['platform'])}</b>\n\n"
            "Введите цену целым числом от 1 ₽ (например: <i>40</i>):"), kb


def desc_screen(d):
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("Без описания", "nodesc"), btn("❌ Отмена", "cancel_flow"))
    return (f"{head(d, 2)} · Описание\nЦена зафиксирована: <b>{esc(d['payment'])} ₽</b>\n\n"
            "Отправьте текст задания или инструкцию. Форматирование и ссылки поддерживаются."), kb


# ---------- шаблоны ----------
def user_templates(uid):
    return load_dict(TEMPLATES_FILE).get(str(uid), [])


def save_templates(uid, lst):
    with misc_lock:
        allt = load_dict(TEMPLATES_FILE)
        allt[str(uid)] = lst
        save_data(TEMPLATES_FILE, allt)


def templates_screen(uid):
    tpls = user_templates(uid)
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("➕ Добавить шаблон", "tpl_add", style='success'))
    if tpls:
        text = (f"🏷 <b>Шаблоны</b> ({len(tpls)}/{TEMPLATES_MAX})\n\n"
                "Готовые посты: откройте шаблон и просто выберите время.")
        for t in tpls:
            kb.add(btn(f"🎁 {t['platform'][:20]} · {t['payment']} ₽", f"tpl_open_{t['id']}"))
    else:
        text = ("🏷 <b>Шаблоны</b>\n\nПока пусто. Добавьте готовый пост один раз, "
                "а дальше только выбирайте время публикации.")
    kb.add(btn("⬅️ В меню", "main_menu"))
    return text, kb


def template_card(t):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(btn("⏱ Выбрать время", f"tpl_go_{t['id']}", style='success'))
    kb.add(btn("✏️ Изменить", f"tpl_edit_{t['id']}"), btn("🗑 Удалить", f"tpl_del_{t['id']}"))
    kb.add(btn("⬅️ К шаблонам", "tpl_menu"))
    desc = f"\n📝 Описание:\n<blockquote>{t['desc']}</blockquote>" if t.get('desc') else "\n📝 Без описания"
    return f"🏷 <b>{esc(t['platform'])} · {esc(t['payment'])} ₽</b>{desc}", kb


# ---------- шаг 3: слоты ----------
def slots_screen(uid, d):
    now = now_msk()
    sched = load_dict(SCHEDULED_FILE)
    history = load_platform_history()
    rem = now.minute % SLOT_STEP_MINUTES
    add_min = SLOT_STEP_MINUTES - rem if rem else SLOT_STEP_MINUTES
    dt = (now + timedelta(minutes=add_min)).replace(second=0, microsecond=0)
    end = now + timedelta(minutes=MAX_AHEAD_MINUTES)

    kb = types.InlineKeyboardMarkup(row_width=1)
    shown = 0
    while dt <= end and dt.date() == now.date():
        m = dt.hour * 60 + dt.minute
        if m < WORK_START_MIN:
            dt += timedelta(minutes=SLOT_STEP_MINUTES)
            continue
        if m > WORK_END_MIN:
            break
        ts = float(int(dt.timestamp()))
        label = dt.strftime("%H:%M")
        ok, code, extra = validate_slot(d['platform'], ts, sched, history)
        if ok:
            kb.add(btn(f"Сегодня · {label}", f"pick_{int(ts)}"))
        elif code == 'busy':
            kb.add(btn(f"🔴 Сегодня · {label} · занято", "slot_busy", style='danger'))
        elif code == 'platform':
            kb.add(btn(f"🔴 Сегодня · {label} · пауза: {d['platform'][:22]}", f"slotpause_{int(extra)}_{int(ts)}", style='danger'))
        shown += 1
        dt += timedelta(minutes=SLOT_STEP_MINUTES)

    if is_owner(uid):
        kb.add(btn("🚀 Опубликовать сейчас", "now_publish"))
    kb.add(btn("💾 Сохранить черновик", "tpl_draft"), btn("🔄 Обновить", "refresh_slots"))
    kb.add(btn("❌ Отмена", "cancel_flow"))

    text = (f"⏱ <b>Шаг 3/4 · Время публикации</b>\n"
            f"🗺 {esc(d['platform'])} · {esc(d['payment'])} ₽\n\n"
            "График: 07:00–23:45 МСК, шаг 15 мин.\n"
            "Бронь — максимум на 1 ч 30 мин вперёд.\n"
            f"Пауза между постами на одну площадку — {PLATFORM_COOLDOWN_SECONDS // 60} мин.")
    if shown == 0:
        text += ("\n\n🌙 Сейчас нет доступных слотов (публикации идут с 07:00 до 23:45 МСК). "
                 "Можно сохранить черновик и вернуться позже.")
    return text, kb


# ---------- шаг 4: подтверждение ----------
def confirm_screen(uid, d):
    cost = plan_booking_cost(uid)
    if is_owner(uid):
        note = "Лимитов у владельца нет."
    elif cost == 'free':
        note = f"Спишется 1 пост из суточного лимита. Останется сегодня: {max(0, daily_left(uid) - 1)}"
    elif cost == 'reserve':
        note = "Суточный лимит исчерпан — спишется 1 резервный пост."
    else:
        note = "⚠️ Лимит исчерпан и резерва нет — подтвердить не получится."
    desc = f"📝 Описание:\n<blockquote>{d['desc']}</blockquote>" if d.get('desc') else "📝 Описание: без описания"
    text = (f"✅ <b>Шаг 4/4 · Подтверждение</b>\n\n"
            f"🗺 Площадка: <b>{esc(d['platform'])}</b>\n"
            f"🎁 Цена: <b>{esc(d['payment'])} ₽</b>\n"
            f"🟢 Время: <b>Сегодня, {fmt_hm(d['slot_ts'])} МСК</b>\n"
            f"{desc}\n\n<i>{note}</i>")
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("✅ Подтвердить публикацию", "confirm_publish", style='success'),
           btn("⬅️ Изменить время", "refresh_slots"),
           btn("❌ Отмена", "cancel_flow"))
    return text, kb


def go_slots(ctx, uid):
    d = flow[uid]
    d['step'] = 'slots'
    text, kb = slots_screen(uid, d)
    render(ctx, text, kb)


def finish_details(ctx, uid):
    """Шаги 1-2 завершены: шаблон сохраняем, бронь продолжаем на шаге 3."""
    d = flow[uid]
    mode = d.get('mode')
    if mode == 'tpl_add':
        tpls = user_templates(uid)
        if len(tpls) >= TEMPLATES_MAX:
            flow.pop(uid, None)
            render(ctx, f"Максимум шаблонов: {TEMPLATES_MAX}. Удалите ненужные.", back_kb("tpl_menu", "⬅️ К шаблонам"))
            return
        t = {"id": int(time.time() * 1000) % 10 ** 9, "platform": d['platform'], "payment": d['payment'], "desc": d.get('desc', '')}
        tpls.append(t)
        save_templates(uid, tpls)
        flow.pop(uid, None)
        text, kb = template_card(t)
        render(ctx, "💾 <b>Шаблон сохранён!</b>\n\n" + text, kb)
        return
    if mode == 'tpl_edit':
        tpls = user_templates(uid)
        for t in tpls:
            if t['id'] == d.get('tpl_id'):
                t.update(platform=d['platform'], payment=d['payment'], desc=d.get('desc', ''))
                save_templates(uid, tpls)
                flow.pop(uid, None)
                text, kb = template_card(t)
                render(ctx, "💾 <b>Шаблон обновлён!</b>\n\n" + text, kb)
                return
        flow.pop(uid, None)
        render(ctx, "⚠️ Шаблон не найден.", back_kb("tpl_menu", "⬅️ К шаблонам"))
        return
    go_slots(ctx, uid)


# ---------- мои публикации ----------
def render_pubs(call):
    uid = call.from_user.id
    posts = load_dict(POSTS_FILE)
    sched = load_dict(SCHEDULED_FILE)
    my_posts = {k: v for k, v in posts.items() if v.get("user_id") == uid or is_owner(uid)}
    my_sched = {k: v for k, v in sched.items() if v.get("user_id") == uid or is_owner(uid)}

    today = now_msk().date()
    hist = load_data(HISTORY_FILE)
    done = []
    if isinstance(hist, list):
        for h in hist:
            try:
                if datetime.fromtimestamp(h.get('ts', 0), MSK).date() == today and (h.get('user_id') == uid or is_owner(uid)):
                    done.append(h)
            except Exception:
                pass

    if not my_sched and not done and not my_posts:
        show(call, "🎁 <b>Мои публикации</b>\n\nНичего не опубликовано.", back_kb())
        return

    kb = types.InlineKeyboardMarkup(row_width=1)
    text = "🎁 <b>Мои публикации</b>\n"
    if my_sched:
        text += "\n⏳ <b>В очереди:</b>\n"
        for ts, info in sorted(my_sched.items(), key=lambda x: float(x[0])):
            who = f" — {esc(cached_name(info.get('user_id')))}" if is_owner(uid) else ""
            text += f"• #{info['slot_num']} · {fmt_hm(ts)} · {esc(info['platform'])} · {esc(info['payment'])} ₽{who}\n"
            kb.add(btn(f"❌ Отменить #{info['slot_num']} ({fmt_hm(ts)})", f"cancel_booking_{ts}"))
    if done:
        text += "\n📣 <b>Опубликовано сегодня:</b>\n"
        for h in done[-10:]:
            who = f" — {esc(cached_name(h.get('user_id')))}" if is_owner(uid) else ""
            text += f"• {fmt_hm(h['ts'])} · {esc(h.get('platform', ''))} · {esc(h.get('payment', ''))} ₽{who}\n"
    if my_posts:
        text += "\n🔓 <b>Ещё открыты в канале:</b>\n"
        for key, p in my_posts.items():
            name = p.get("slot_num", f"ЗАДАНИЕ-{key}")
            text += f"• {esc(name)} · {esc(p.get('platform', ''))}\n"
            kb.add(btn(f"🔒 Закрыть {name}", f"close_{key}"))
    kb.add(btn("⬅️ В меню", "main_menu"))
    show(call, text, kb)


# ---------- админы (для владельцев) ----------
def admin_entries():
    users = load_dict(DB_FILE)
    return {uid: e for uid, e in users.items() if isinstance(e, dict)}


def admin_row_text(uid, e):
    left = max(0, int(e.get('expire', 0) - time.time())) if e.get('expire', 0) > 0 else 0
    term = f"{left // 86400} дн." if left > 0 else "истёк"
    return f"{cached_name(uid)} · {term} · {e.get('daily', DEFAULT_DAILY_LIMIT)} в день"


def admins_screen():
    entries = admin_entries()
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("➕ Выдать админку", "adm_new", style='success'))
    for uid, e in sorted(entries.items(), key=lambda x: -x[1].get('expire', 0)):
        kb.add(btn(admin_row_text(uid, e), f"adm_u_{uid}"))
    kb.add(btn("⬅️ В меню", "main_menu"))
    text = f"🛠 <b>Админы</b> ({len(entries)})\n\nНажмите на человека, чтобы изменить лимит или забрать админку."
    return text, kb


def admin_card(uid):
    e = get_user(uid)
    left = days_left_seconds(uid)
    name = cached_name(uid)
    title = f"<b>{esc(name)}</b> · ID <code>{uid}</code>" if not name.startswith("ID ") else f"<b>ID</b> <code>{uid}</code>"
    text = (f"👤 {title}\n\n"
            f"• Админка: <b>{fmt_left(left) if left > 0 else 'не активна'}</b>\n"
            f"• Постов в день: <b>{e.get('daily', DEFAULT_DAILY_LIMIT)}</b>\n"
            f"• Сегодня: <b>{daily_published(int(uid))} опубликовано</b>, в очереди {queued_count(int(uid))}\n"
            f"• Резерв: <b>{reserve_posts(uid)}</b>")
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("✏️ Постов в день", f"adm_daily_{uid}"),
           btn("⏳ Продлить дни", f"adm_days_{uid}"),
           btn("🗑 Забрать админку", f"adm_del_{uid}", style='danger'),
           btn("⬅️ К списку", "adm_list"))
    return text, kb


# ============================================================
#                    ФОНОВЫЕ ПОТОКИ
# ============================================================
def publish_scheduled(ts_str, info_hint):
    # Сначала забираем бронь: если её уже взял другой поток/копия бота — тихо выходим (без дубля поста)
    info = claim_booking(ts_str)
    if info is None:
        return
    uid = info['user_id']
    username = info.get('username')
    slot_num = info['slot_num']
    platform, payment = info['platform'], info['payment']

    ids = None
    try:
        ids = publish_shift(uid, username, info['final_text'], platform, payment, CHANNELS)
    except Exception as e:
        print(f"[LOG] Ошибка автопубликации: {e}", flush=True)

    if ids is None:
        release_booking_effects(ts_str, info)
        notify_user(uid, f"❌ Не удалось опубликовать пост #{slot_num} ({esc(platform)}). Бронь снята, лимит возвращён — попробуйте ещё раз.")
        return

    try:
        if not info.get('credit') and not is_owner(uid):
            daily_inc(uid)
        save_to_history(uid, username, info['final_text'], platform, payment)
        update_stats(uid, username, platform)
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(btn("🎄 Новый набор", "create"), btn("📱 Меню", "main_menu"))
        conf = notify_user(uid, f"🚀 <b>Ваш пост #{slot_num} опубликован в канале!</b>", reply_markup=kb)
        register_active_post(slot_num, uid, ids, platform, payment, conf.message_id if conf else None)
        print(f"[LOG] Пост #{slot_num} опубликован.", flush=True)
    except Exception as e:
        print(f"[LOG] Ошибка после публикации #{slot_num}: {e}", flush=True)
        try:
            register_active_post(slot_num, uid, ids, platform, payment)
        except Exception:
            pass


def cancel_missed_booking(ts_str):
    info = claim_booking(ts_str)
    if info:
        release_booking_effects(ts_str, info)
        notify_user(info['user_id'],
                    f"⚠️ Бот был недоступен, и пост #{info['slot_num']} на <code>{fmt_hm(ts_str)} МСК</code> "
                    f"({esc(info['platform'])}) не вышел вовремя. Бронь снята, лимит возвращён — забронируйте заново.")


def scheduled_posts_checker():
    while True:
        try:
            sched = load_dict(SCHEDULED_FILE)
            now_ts = time.time()
            for ts_str, info in sorted(sched.items(), key=lambda x: float(x[0])):
                try:
                    slot_ts = float(ts_str)
                    if not info.get('reminded') and now_ts < slot_ts <= now_ts + REMINDER_BEFORE_SECONDS:
                        update_booking(ts_str, reminded=True)
                        mins = max(1, round((slot_ts - now_ts) / 60))
                        notify_user(info['user_id'],
                                    f"⏰ <b>Напоминание!</b> Пост #{info['slot_num']} ({esc(info['platform'])}) "
                                    f"выйдет в <code>{fmt_hm(slot_ts)} МСК</code> — через ~{mins} мин.")
                    if now_ts >= slot_ts:
                        if now_ts - slot_ts > MISSED_GRACE_SECONDS:
                            cancel_missed_booking(ts_str)
                        else:
                            publish_scheduled(ts_str, info)
                except Exception as e:
                    print(f"[LOG] Ошибка брони {ts_str}: {e}", flush=True)
        except Exception as e:
            print(f"[LOG] Ошибка потока расписания: {e}", flush=True)
        time.sleep(1)


def auto_close_checker():
    while True:
        try:
            expired = []
            with posts_lock:
                posts = load_dict(POSTS_FILE)
                now = time.time()
                for key, p in list(posts.items()):
                    if now - p.get("created_at", 0) >= AUTO_CLOSE_TIME:
                        expired.append(p.get("message_ids", {}))
                        del posts[key]
                if expired:
                    save_data(POSTS_FILE, posts)
            for ids in expired:
                if ids:
                    close_posts_in_channels(ids)
        except Exception as e:
            print(f"[LOG] Ошибка автозакрытия: {e}", flush=True)
        time.sleep(15)


def send_channel_notice(text):
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(btn("🎁 Как начать работу", url=HOWTO_URL))
    for ch in CHANNELS:
        try:
            bot.send_message(cid(ch), text, parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            print(f"[LOG] Не удалось отправить сообщение в {ch}: {e}", flush=True)


def notices_checker():
    """В 00:00 и 07:00 МСК шлёт в канал сообщения о паузе и возобновлении (по разу в сутки)."""
    while True:
        try:
            now = now_msk()
            day = now.strftime('%Y-%m-%d')
            for kind, hour, text in (("sleep", SLEEP_NOTICE_HOUR, SLEEP_NOTICE_TEXT),
                                     ("wake", WAKE_NOTICE_HOUR, WAKE_NOTICE_TEXT)):
                # окно 10 минут: если бот перезапустился рядом с этим временем, сообщение всё равно уйдёт
                if now.hour == hour and now.minute < 10:
                    sent = load_dict(NOTICES_FILE)
                    if sent.get(kind) != day:
                        sent[kind] = day
                        save_data(NOTICES_FILE, sent)   # сначала отметка, потом отправка — без дублей
                        send_channel_notice(text)
                        print(f"[LOG] Отправлено сообщение в канал: {kind}", flush=True)
        except Exception as e:
            print(f"[LOG] Ошибка потока уведомлений: {e}", flush=True)
        time.sleep(20)


def make_backup_file():
    name = os.path.join(DATA_DIR, f"backup_{now_msk().strftime('%Y%m%d_%H%M%S')}.zip")
    with zipfile.ZipFile(name, 'w', zipfile.ZIP_DEFLATED) as z:
        for root, _, files in os.walk(DATA_DIR):
            for f in files:
                if f.endswith('.json'):
                    z.write(os.path.join(root, f), arcname=f)
    return name


def backup_scheduler():
    while True:
        time.sleep(86400)
        try:
            name = make_backup_file()
            for owner in OWNER_ID:
                try:
                    with open(name, 'rb') as doc:
                        bot.send_document(owner, doc, caption="📦 Авто-бэкап (раз в сутки)")
                except Exception:
                    pass
            os.remove(name)
        except Exception:
            pass


# ============================================================
#                       КОМАНДЫ
# ============================================================
@bot.message_handler(commands=['start', 'menu'])
def start_cmd(message):
    remember_user(message.from_user)
    if is_banned(message.from_user.id):
        return
    flow.pop(message.from_user.id, None)
    send_main(message.chat.id, message.from_user.id)


@bot.message_handler(commands=['cancel'])
def cancel_cmd(message):
    flow.pop(message.from_user.id, None)
    bot.reply_to(message, "Действие отменено. /menu — главное меню.")


def owner_args(message, usage, need=1):
    if not is_owner(message.from_user.id):
        return None
    parts = message.text.split()[1:]
    if len(parts) < need:
        bot.reply_to(message, usage, parse_mode="HTML")
        return None
    return parts


@bot.message_handler(commands=['admin'])
def admin_cmd(message):
    if is_owner(message.from_user.id):
        bot.reply_to(message, ADMIN_HELP, parse_mode="HTML")


@bot.message_handler(commands=['give'])
def give_cmd(message):
    a = owner_args(message, "Формат: <code>/give ID ДНИ [ПОСТОВ_В_ДЕНЬ]</code>", 2)
    if not a or not a[0].isdigit() or not a[1].isdigit():
        return
    e = get_user(a[0])
    exp = max(e.get('expire', 0), time.time()) + int(a[1]) * 86400
    fields = {'expire': exp}
    if len(a) > 2 and a[2].isdigit() and int(a[2]) >= 1:
        fields['daily'] = int(a[2])
    e = update_user(a[0], **fields)
    bot.reply_to(message, f"✅ <code>{a[0]}</code>: активна до <code>{fmt_dt(exp)}</code>, постов в день: {e.get('daily')}", parse_mode="HTML")
    notify_user(a[0], f"🎄 <b>Вам выдана админка на {a[1]} дн.!</b> Нажмите /menu")


@bot.message_handler(commands=['reserve'])
def reserve_cmd(message):
    a = owner_args(message, "Формат: <code>/reserve ID N</code>", 2)
    if not a or not a[0].isdigit() or not a[1].lstrip('-').isdigit():
        return
    adjust_reserve(a[0], int(a[1]))
    bot.reply_to(message, f"✅ <code>{a[0]}</code>: резерв {int(a[1]):+d}. Теперь: <b>{reserve_posts(a[0])}</b>", parse_mode="HTML")


@bot.message_handler(commands=['del'])
def del_cmd(message):
    a = owner_args(message, "Формат: <code>/del ID</code>")
    if not a:
        return
    with misc_lock:
        users = load_dict(DB_FILE)
        found = users.pop(a[0], None) is not None
        if found:
            save_data(DB_FILE, users)
    bot.reply_to(message, f"🗑 Админка <code>{a[0]}</code> {'забрана' if found else 'не найдена'}.", parse_mode="HTML")


@bot.message_handler(commands=['ban', 'unban'])
def ban_cmd(message):
    a = owner_args(message, "Формат: <code>/ban ID</code> или <code>/unban ID</code>")
    if not a:
        return
    bl = [str(x) for x in load_data(BAN_FILE)]
    if message.text.startswith('/ban'):
        if a[0] not in bl:
            bl.append(a[0])
        txt = "⛔ забанен"
    else:
        bl = [x for x in bl if x != a[0]]
        txt = "✅ разбанен"
    save_data(BAN_FILE, bl)
    bot.reply_to(message, f"Пользователь <code>{a[0]}</code> {txt}.", parse_mode="HTML")


@bot.message_handler(commands=['user'])
def user_cmd(message):
    a = owner_args(message, "Формат: <code>/user ID</code>")
    if not a or not a[0].isdigit():
        return
    text, _ = admin_card(a[0])
    bot.reply_to(message, text + f"\n• Бан: <b>{'да' if is_banned(a[0]) else 'нет'}</b>", parse_mode="HTML")


@bot.message_handler(commands=['stats'])
def stats_cmd(message):
    if not is_owner(message.from_user.id):
        return
    s = load_dict(STATS_FILE)
    text = (f"📊 <b>Статистика {BRAND}:</b>\n\n"
            f"• Админов в базе: <code>{len(admin_entries())}</code>\n"
            f"• Заблокированных: <code>{len(load_data(BAN_FILE))}</code>\n"
            f"• Броней в очереди: <code>{len(load_dict(SCHEDULED_FILE))}</code>\n"
            f"• Записей в истории: <code>{len(load_data(HISTORY_FILE))}</code>")
    plats = s.get("platforms", {})
    if plats:
        text += "\n\n🏆 <b>Топ площадок:</b>\n"
        for i, (n, c) in enumerate(sorted(plats.items(), key=lambda x: x[1], reverse=True)[:7], 1):
            text += f"{i}. {esc(n)} — <code>{c}</code>\n"
    users = s.get("users", {})
    if users:
        text += "\n🎅 <b>Топ исполнителей:</b>\n"
        for i, (uid, info) in enumerate(sorted(users.items(), key=lambda x: x[1].get("count", 0), reverse=True)[:5], 1):
            un = f"@{info['username']}" if info.get("username") else "без username"
            text += f"{i}. <code>{uid}</code> {esc(un)} — <code>{info.get('count', 0)}</code>\n"
    bot.reply_to(message, text, parse_mode="HTML")


@bot.message_handler(commands=['broadcast'])
def broadcast_cmd(message):
    if not is_owner(message.from_user.id):
        return
    body = message.text.replace('/broadcast', '', 1).strip()
    if not body:
        bot.reply_to(message, "Формат: <code>/broadcast ТЕКСТ</code>", parse_mode="HTML")
        return
    ok = fail = 0
    for uid in list(admin_entries().keys()):
        try:
            bot.send_message(int(uid), f"📢 <b>Сообщение от администрации:</b>\n\n{esc(body)}", parse_mode="HTML")
            ok += 1
            time.sleep(0.1)
        except Exception:
            fail += 1
    bot.reply_to(message, f"📢 Готово. Успешно: <code>{ok}</code>, ошибок: <code>{fail}</code>", parse_mode="HTML")


@bot.message_handler(commands=['history'])
def history_cmd(message):
    if not is_owner(message.from_user.id):
        return
    h = load_data(HISTORY_FILE)
    if not h:
        bot.reply_to(message, "📜 История пуста.")
        return
    for item in h[-5:]:
        try:
            bot.send_message(message.chat.id,
                             f"▪️ <code>{item['timestamp']}</code> · <code>{item['user_id']}</code> ({esc(item['username'])})\n\n{item['text']}",
                             parse_mode="HTML")
        except Exception as e:
            print(f"[LOG] История: {e}", flush=True)


@bot.message_handler(commands=['backup'])
def backup_cmd(message):
    if not is_owner(message.from_user.id):
        return
    try:
        name = make_backup_file()
        with open(name, 'rb') as doc:
            bot.send_document(message.chat.id, doc, caption=f"📦 Бэкап {BRAND}")
        os.remove(name)
    except Exception as e:
        bot.reply_to(message, f"❌ Ошибка бэкапа: {e}")


# ============================================================
#                       CALLBACKS
# ============================================================
def start_checks(call):
    """Проверки перед созданием поста. True — можно продолжать."""
    uid = call.from_user.id
    if not check_channel_subscription(uid):
        answer(call)
        kb = types.InlineKeyboardMarkup()
        kb.add(btn("📢 Подписаться на канал", url=CHANNEL_URL))
        bot.send_message(call.message.chat.id, "❄️ Сначала подпишитесь на наш канал, затем возвращайтесь!", reply_markup=kb)
        return False
    if not has_access(uid):
        answer(call)
        bot.send_message(call.message.chat.id, no_access_text(uid), parse_mode="HTML")
        return False
    return True


@bot.callback_query_handler(func=lambda c: True)
def callback_handler(call):
    uid = call.from_user.id
    data = call.data
    remember_user(call.from_user)
    if is_banned(uid):
        return

    # ---- кнопка под постом в канале ----
    if data.startswith("spam_"):
        key = (uid, call.message.message_id)
        if key in spam_seen:
            answer(call, "Автор уже уведомлён ❄️", True)
            return
        spam_seen.add(key)
        mention = f"@{call.from_user.username}" if call.from_user.username else \
            f'<a href="tg://user?id={uid}">{esc(call.from_user.first_name or "Исполнитель")}</a>'
        notify_user(data.replace("spam_", ""),
                    f"❄️ <b>У исполнителя спам-блок!</b>\n\n• {mention} (ID <code>{uid}</code>) хочет взять ваше задание, "
                    "но не может написать первым. Напишите ему сами.")
        answer(call, "✅ Автор задания уведомлён — он напишет вам сам.", True)
        return

    # ---- меню ----
    if data == "main_menu":
        answer(call)
        flow.pop(uid, None)
        show_main(call)

    elif data == "cancel_flow":
        answer(call)
        flow.pop(uid, None)
        show_main(call)

    elif data == "info":
        answer(call)
        kb = types.InlineKeyboardMarkup(row_width=1)
        kb.add(btn("🎁 Как начать работу", url=HOWTO_URL), btn("📢 Наш канал", url=CHANNEL_URL), btn("⬅️ В меню", "main_menu"))
        show(call,
             "ℹ️ <b>Информация и правила</b>\n\n"
             "<b>Оформление заданий</b>\n"
             "• Площадка из списка или своя, цена — целое число от 1 ₽\n"
             "• В описании — понятная инструкция и ссылка\n\n"
             "<b>Слоты</b>\n"
             "• 07:00–23:45 МСК, шаг 15 минут\n"
             "• Бронь — до 1 ч 30 мин вперёд\n"
             f"• Пауза между постами одной площадки — {PLATFORM_COOLDOWN_SECONDS // 60} минут\n"
             "• Отмена брони возвращает лимит и освобождает слот\n"
             f"• Пост закрывается автоматически через {AUTO_CLOSE_TIME // 3600} ч\n\n"
             f"🚨 <i>За нарушение правил доступ аннулируется без возврата средств.</i>\n"
             f"Поддержка: {SUPPORT_USERNAME}", kb)

    elif data == "my_admin":
        answer(call)
        kb = types.InlineKeyboardMarkup(row_width=1)
        if is_owner(uid):
            text = "👑 <b>Моя админка</b>\n\nСтатус: <b>Владелец</b>. Лимиты на вас не действуют."
            kb.add(btn("🛠 Админы", "adm_list"))
        else:
            left = days_left_seconds(uid)
            lim = user_daily_limit(uid)
            text = (
                "🎅 <b>Моя админка</b>\n\n"
                f"• Тариф: <b>Админка · {lim} {posts_word(lim)} в сутки</b>\n"
                f"• Статус: <b>{'активна' if left > 0 else 'не активна'}</b>, осталось {fmt_left(left)}\n"
                f"• Основной лимит: <b>сегодня {daily_published(uid) + queued_count(uid, True)}/{lim}</b> (в очереди: {queued_count(uid)})\n"
                f"• Резерв: <b>{reserve_posts(uid)} {posts_word(reserve_posts(uid))}</b> — суточный лимит не тратят\n"
                f"• Ваш ID: <code>{uid}</code>\n\n"
                f"Продлить доступ или получить резерв: {SUPPORT_USERNAME}"
            )
        kb.add(btn("⬅️ В меню", "main_menu"))
        show(call, text, kb)

    elif data == "schedule":
        answer(call)
        now = now_msk()
        sched = load_dict(SCHEDULED_FILE)
        rem = now.minute % SLOT_STEP_MINUTES
        dt = (now + timedelta(minutes=SLOT_STEP_MINUTES - rem if rem else SLOT_STEP_MINUTES)).replace(second=0, microsecond=0)
        end = now + timedelta(hours=2)
        lines = []
        while dt <= end and dt.date() == now.date():
            m = dt.hour * 60 + dt.minute
            if m > WORK_END_MIN:
                break
            if m >= WORK_START_MIN:
                info = sched.get(str(int(dt.timestamp())))
                if info:
                    lines.append(f"🔴 {dt.strftime('%H:%M')} · занято — {esc(info['platform'])}")
                else:
                    lines.append(f"🟢 {dt.strftime('%H:%M')} · свободно")
            dt += timedelta(minutes=SLOT_STEP_MINUTES)
        body = "\n".join(lines) if lines else "Сейчас нет слотов: публикации идут с 07:00 до 23:45 МСК."
        show(call, f"❄️ <b>Расписание · ближайшие 2 часа</b>\n\n{body}\n\n"
                   f"<i>Между постами одной площадки — минимум {PLATFORM_COOLDOWN_SECONDS // 60} минут.</i>", back_kb())

    # ---- мои публикации ----
    elif data == "my_pubs":
        answer(call)
        render_pubs(call)

    elif data.startswith("close_"):
        key = data.replace("close_", "")
        result, ids = "missing", {}
        with posts_lock:
            posts = load_dict(POSTS_FILE)
            p = posts.get(key)
            if p:
                if p.get("user_id") == uid or is_owner(uid):
                    ids = p.get("message_ids", {})
                    del posts[key]
                    save_data(POSTS_FILE, posts)
                    result = "closed"
                else:
                    result = "forbidden"
        if result == "closed":
            close_posts_in_channels(ids)
            answer(call, "✅ Задание закрыто досрочно!", True)
        elif result == "forbidden":
            answer(call, "⛔ Можно закрыть только своё задание.", True)
        else:
            answer(call, "⚠️ Уже закрыто или не найдено.", True)
        render_pubs(call)

    elif data.startswith("cancel_booking_"):
        ts = data.replace("cancel_booking_", "")
        removed = None
        with booking_lock:
            info = load_dict(SCHEDULED_FILE).get(ts)
            if info and (info.get("user_id") == uid or is_owner(uid)):
                removed = remove_booking(ts, drop_history=True)
        if removed:
            answer(call, "Бронь отменена, лимит возвращён.")
            if removed.get("user_id") != uid:
                notify_user(removed["user_id"],
                            f"❌ Ваша бронь #{removed['slot_num']} на <code>{fmt_dt(ts)}</code> "
                            f"({esc(removed['platform'])}) отменена администратором.")
        else:
            answer(call, "⚠️ Бронь не найдена (уже опубликована или отменена).", True)
        render_pubs(call)

    # ---- шаблоны ----
    elif data == "tpl_menu":
        answer(call)
        flow.pop(uid, None)
        text, kb = templates_screen(uid)
        show(call, text, kb)

    elif data == "tpl_add":
        if not has_access(uid):
            answer(call)
            show(call, no_access_text(uid), back_kb("tpl_menu", "⬅️ К шаблонам"))
            return
        if len(user_templates(uid)) >= TEMPLATES_MAX:
            answer(call, f"Максимум шаблонов: {TEMPLATES_MAX}. Удалите ненужные.", True)
            return
        answer(call)
        flow[uid] = {'step': 'platform', 'mode': 'tpl_add'}
        text, kb = platforms_screen(flow[uid])
        show(call, text, kb)

    elif data.startswith("tpl_open_"):
        tid = data.replace("tpl_open_", "")
        t = next((x for x in user_templates(uid) if str(x['id']) == tid), None)
        if not t:
            answer(call, "⚠️ Шаблон не найден.", True)
            return
        answer(call)
        text, kb = template_card(t)
        show(call, text, kb)

    elif data.startswith("tpl_go_"):
        tid = data.replace("tpl_go_", "")
        t = next((x for x in user_templates(uid) if str(x['id']) == tid), None)
        if not t:
            answer(call, "⚠️ Шаблон не найден.", True)
            return
        if not start_checks(call):
            return
        answer(call)
        flow[uid] = {'step': 'slots', 'platform': t['platform'], 'payment': t['payment'], 'desc': t.get('desc', '')}
        go_slots(call, uid)

    elif data.startswith("tpl_edit_"):
        tid = data.replace("tpl_edit_", "")
        t = next((x for x in user_templates(uid) if str(x['id']) == tid), None)
        if not t:
            answer(call, "⚠️ Шаблон не найден.", True)
            return
        answer(call)
        flow[uid] = {'step': 'platform', 'mode': 'tpl_edit', 'tpl_id': t['id']}
        text, kb = platforms_screen(flow[uid])
        show(call, text, kb)

    elif data.startswith("tpl_del_"):
        tid = data.replace("tpl_del_", "")
        save_templates(uid, [x for x in user_templates(uid) if str(x['id']) != tid])
        answer(call, "🗑 Шаблон удалён")
        text, kb = templates_screen(uid)
        show(call, text, kb)

    elif data == "tpl_draft":
        d = flow.get(uid)
        if not d or 'payment' not in d:
            answer(call, "⚠️ Нечего сохранять.", True)
            return
        tpls = user_templates(uid)
        if not any(t['platform'] == d['platform'] and t['payment'] == d['payment'] and t.get('desc', '') == d.get('desc', '') for t in tpls):
            if len(tpls) >= TEMPLATES_MAX:
                answer(call, f"Максимум шаблонов: {TEMPLATES_MAX}. Удалите ненужные.", True)
                return
            tpls.append({"id": int(time.time() * 1000) % 10 ** 9, "platform": d['platform'],
                         "payment": d['payment'], "desc": d.get('desc', '')})
            save_templates(uid, tpls)
        answer(call, "💾 Черновик сохранён в «Шаблоны».", True)

    # ---- мастер создания ----
    elif data == "create":
        if not start_checks(call):
            return
        answer(call)
        flow[uid] = {'step': 'platform'}
        text, kb = platforms_screen(flow[uid])
        show(call, text, kb)

    elif data == "back_plat":
        answer(call)
        d = flow.setdefault(uid, {})
        d['step'] = 'platform'
        text, kb = platforms_screen(d)
        show(call, text, kb)

    elif data == "plat_manual":
        answer(call)
        d = flow.setdefault(uid, {})
        d['step'] = 'platform_text'
        show(call, f"{head(d, 1)} · Площадка\n\n✍️ Введите название площадки сообщением:", cancel_kb())

    elif data.startswith("plat_"):
        try:
            name = PLATFORM_LIST[int(data.replace("plat_", ""))]
        except Exception:
            answer(call)
            return
        answer(call)
        d = flow.setdefault(uid, {})
        d.update(platform=name, step='price')
        text, kb = price_screen(d)
        show(call, text, kb)

    elif data == "nodesc":
        d = flow.get(uid)
        if not d or 'payment' not in d:
            answer(call, "⚠️ Данные потеряны. Начните заново.", True)
            return
        answer(call)
        d['desc'] = ''
        finish_details(call, uid)

    elif data == "refresh_slots":
        d = flow.get(uid)
        if not d or 'payment' not in d:
            answer(call, "⚠️ Данные потеряны. Начните заново.", True)
            return
        answer(call, "🔄 Сетка обновлена!")
        d['step'] = 'slots'
        text, kb = slots_screen(uid, d)
        show(call, text, kb)

    elif data == "slot_busy":
        answer(call, slot_error_text('busy', None, ''), True)

    elif data.startswith("slotpause_"):
        platform = flow.get(uid, {}).get('platform', 'Площадка')
        try:
            parts = data.replace("slotpause_", "").split("_")
            answer(call, slot_error_text('platform', float(parts[0]), platform, float(parts[1])), True)
        except Exception:
            answer(call, f"⏳ Пауза площадки — {PLATFORM_COOLDOWN_SECONDS // 60} мин между постами.", True)

    elif data.startswith("pick_"):
        d = flow.get(uid)
        if not d or 'payment' not in d:
            answer(call, "⚠️ Данные потеряны. Начните заново.", True)
            return
        try:
            slot_ts = float(data.replace("pick_", ""))
        except ValueError:
            answer(call, "⚠️ Некорректное время.", True)
            return
        ok, code, extra = validate_slot(d['platform'], slot_ts, load_dict(SCHEDULED_FILE), load_platform_history())
        if not ok:
            answer(call, slot_error_text(code, extra, d['platform'], slot_ts), True)
            text, kb = slots_screen(uid, d)
            show(call, text, kb)
            return
        answer(call)
        d['slot_ts'] = slot_ts
        d['step'] = 'confirm'
        text, kb = confirm_screen(uid, d)
        show(call, text, kb)

    elif data == "confirm_publish":
        d = flow.get(uid)
        if not d or 'slot_ts' not in d:
            answer(call, "⚠️ Данные потеряны. Начните заново.", True)
            return
        ok, code, extra = try_book(uid, call.from_user.username, d, d['slot_ts'])
        if not ok:
            if code == 'limit':
                answer(call, limit_text(uid), True)
                show(call, limit_text(uid), back_kb())
                return
            answer(call, slot_error_text(code, extra, d['platform'], d['slot_ts']), True)
            d.pop('slot_ts', None)
            d['step'] = 'slots'
            text, kb = slots_screen(uid, d)
            show(call, text, kb)
            return
        answer(call)
        t = d['slot_ts']
        flow.pop(uid, None)
        kb = types.InlineKeyboardMarkup(row_width=1)
        kb.add(btn("🎁 Мои публикации", "my_pubs"), btn("⬅️ В меню", "main_menu"))
        show(call,
             f"✅ <b>Пост #{extra} забронирован на {fmt_hm(t)} МСК!</b>\n"
             "Бот опубликует его в канале сам, а за 10 минут пришлёт напоминание. 🎄", kb)

    elif data == "now_publish":
        if not is_owner(uid):
            return
        d = flow.pop(uid, None)          # забираем сразу: повторное нажатие не создаст второй пост
        if not d or 'payment' not in d:
            answer(call, "⚠️ Данные потеряны или пост уже отправлен.", True)
            return
        answer(call)
        slot_num = get_next_slot_id()
        final_text = build_shift_text(d['platform'], d['payment'], d.get('desc', ''))
        try:
            ids = publish_shift(uid, call.from_user.username, final_text, d['platform'], d['payment'], CHANNELS)
            register_active_post(slot_num, uid, ids, d['platform'], d['payment'])
            save_to_history(uid, call.from_user.username, final_text, d['platform'], d['payment'])
            update_stats(uid, call.from_user.username, d['platform'])
            show(call, f"🚀 <b>Пост #{slot_num} опубликован вне очереди!</b>", back_kb())
        except Exception as e:
            show(call, f"❌ Ошибка публикации: {esc(e)}", back_kb())

    # ---- админы (только владельцы) ----
    elif data.startswith("adm_"):
        if not is_owner(uid):
            return
        if data == "adm_list":
            answer(call)
            flow.pop(uid, None)
            text, kb = admins_screen()
            show(call, text, kb)
        elif data == "adm_new":
            answer(call)
            flow[uid] = {'step': 'adm_new_id'}
            show(call, "➕ <b>Выдать админку</b>\n\nВведите Telegram ID человека (только цифры):", back_kb("adm_list", "⬅️ К списку"))
        elif data.startswith("adm_u_"):
            answer(call)
            text, kb = admin_card(data.replace("adm_u_", ""))
            show(call, text, kb)
        elif data.startswith("adm_daily_"):
            target = data.replace("adm_daily_", "")
            answer(call)
            flow[uid] = {'step': 'adm_set_daily', 'target': target}
            show(call, f"✏️ <b>Постов в день</b> для {esc(cached_name(target))}\n\nВведите число от 1:",
                 back_kb(f"adm_u_{target}", "⬅️ Назад"))
        elif data.startswith("adm_days_"):
            target = data.replace("adm_days_", "")
            answer(call)
            flow[uid] = {'step': 'adm_add_days', 'target': target}
            show(call, f"⏳ <b>Продлить админку</b> для {esc(cached_name(target))}\n\nНа сколько дней? Введите число от 1:",
                 back_kb(f"adm_u_{target}", "⬅️ Назад"))
        elif data.startswith("adm_del_"):
            target = data.replace("adm_del_", "")
            answer(call)
            kb = types.InlineKeyboardMarkup(row_width=1)
            kb.add(btn("🗑 Да, забрать", f"adm_delok_{target}", style='danger'), btn("⬅️ Нет, назад", f"adm_u_{target}"))
            show(call, f"Забрать админку у {esc(cached_name(target))}?", kb)
        elif data.startswith("adm_delok_"):
            target = data.replace("adm_delok_", "")
            with misc_lock:
                users = load_dict(DB_FILE)
                users.pop(target, None)
                save_data(DB_FILE, users)
            answer(call, "🗑 Админка забрана.")
            notify_user(target, "❄️ Ваша админка снята администратором.")
            text, kb = admins_screen()
            show(call, text, kb)


# ============================================================
#                    ТЕКСТОВЫЕ ВВОДЫ
# ============================================================
@bot.message_handler(content_types=['text'])
def text_handler(message):
    uid = message.from_user.id
    remember_user(message.from_user)
    if is_banned(uid) or (message.text or "").startswith('/'):
        return
    d = flow.get(uid)
    if not d:
        return
    txt = message.text.strip()
    step = d.get('step')

    # ---- мастер ----
    if step == 'platform':
        bot.reply_to(message, "Выберите площадку кнопкой или нажмите «✍️ Написать вручную».")
    elif step == 'platform_text':
        d.update(platform=txt[:40], step='price')
        text, kb = price_screen(d)
        bot.send_message(message.chat.id, text, parse_mode="HTML", reply_markup=kb)
    elif step == 'price':
        price = parse_int(txt)
        if price is None:
            bot.reply_to(message, "❌ Введите цену целым числом от 1 ₽ (например: 40).")
            return
        d.update(payment=price, step='desc')
        text, kb = desc_screen(d)
        bot.send_message(message.chat.id, text, parse_mode="HTML", reply_markup=kb)
    elif step == 'desc':
        if len(txt) > 700:
            bot.reply_to(message, "❌ Слишком длинно: максимум 700 символов. Сократите текст.")
            return
        d['desc'] = getattr(message, 'html_text', None) or esc(txt)
        finish_details(message, uid)

    # ---- админы ----
    elif step == 'adm_new_id' and is_owner(uid):
        if not txt.isdigit():
            bot.reply_to(message, "❌ Введите только цифры ID:")
            return
        d.update(target=txt, step='adm_new_days')
        bot.send_message(message.chat.id, "На сколько дней выдать админку? Введите число от 1:")
    elif step == 'adm_new_days' and is_owner(uid):
        days = parse_int(txt)
        if days is None:
            bot.reply_to(message, "❌ Введите число дней от 1:")
            return
        d.update(days=days, step='adm_new_daily')
        bot.send_message(message.chat.id, f"Сколько постов в день разрешить? Введите число от 1 (обычно {DEFAULT_DAILY_LIMIT}):")
    elif step == 'adm_new_daily' and is_owner(uid):
        daily = parse_int(txt)
        if daily is None:
            bot.reply_to(message, "❌ Введите число постов в день от 1:")
            return
        target = d['target']
        exp = max(get_user(target).get('expire', 0), time.time()) + d['days'] * 86400
        update_user(target, expire=exp, daily=daily)
        flow.pop(uid, None)
        notify_user(target, f"🎄 <b>Вам выдана админка на {d['days']} дн.!</b> Постов в день: {daily}. Нажмите /menu")
        text, kb = admin_card(target)
        bot.send_message(message.chat.id, "✅ <b>Админка выдана!</b>\n\n" + text, parse_mode="HTML", reply_markup=kb)
    elif step == 'adm_set_daily' and is_owner(uid):
        daily = parse_int(txt)
        if daily is None:
            bot.reply_to(message, "❌ Введите число от 1:")
            return
        target = d['target']
        update_user(target, daily=daily)
        flow.pop(uid, None)
        notify_user(target, f"🎅 Ваш лимит изменён: <b>{daily} {posts_word(daily)} в день</b>.")
        text, kb = admin_card(target)
        bot.send_message(message.chat.id, "✅ <b>Лимит обновлён!</b>\n\n" + text, parse_mode="HTML", reply_markup=kb)
    elif step == 'adm_add_days' and is_owner(uid):
        days = parse_int(txt)
        if days is None:
            bot.reply_to(message, "❌ Введите число дней от 1:")
            return
        target = d['target']
        exp = max(get_user(target).get('expire', 0), time.time()) + days * 86400
        update_user(target, expire=exp)
        flow.pop(uid, None)
        notify_user(target, f"🎄 Ваша админка продлена на <b>{days} дн.</b>")
        text, kb = admin_card(target)
        bot.send_message(message.chat.id, "✅ <b>Админка продлена!</b>\n\n" + text, parse_mode="HTML", reply_markup=kb)


# ============================================================
#                         ЗАПУСК
# ============================================================
threading.Thread(target=auto_close_checker, daemon=True).start()
threading.Thread(target=backup_scheduler, daemon=True).start()
threading.Thread(target=notices_checker, daemon=True).start()
threading.Thread(target=scheduled_posts_checker, daemon=True).start()

if __name__ == '__main__':
    try:
        bot.set_my_commands([
            types.BotCommand("start", "Главное меню"),
            types.BotCommand("menu", "Главное меню"),
            types.BotCommand("cancel", "Отменить действие"),
        ])
    except Exception:
        pass
    print(f"🎄 Бот {BRAND} запущен! Данные: {DATA_DIR}", flush=True)
    while True:
        try:
            bot.polling(none_stop=True, timeout=30, long_polling_timeout=30, skip_pending=True)
        except Exception as e:
            if '409' in str(e) or 'Conflict' in str(e):
                print("⚠️ ЗАПУЩЕНО ДВЕ КОПИИ БОТА с одним токеном (Telegram: Conflict 409). "
                      "Остановите лишнюю на хостинге, иначе возможны дубли постов.", flush=True)
            print(f"❌ Сбой: {e}. Переподключение...", flush=True)
            time.sleep(5)
