import asyncio
import hashlib
import random
import re
import sqlite3
import time
from datetime import date

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import (CallbackQuery, InlineKeyboardButton,
                           InlineKeyboardMarkup, LabeledPrice, Message,
                           PreCheckoutQuery, ReplyKeyboardRemove)

# ---------------- НАСТРОЙКИ ----------------
BOT_TOKEN = "9299303396:AAHnFkNPjS0zNS8sBlMqrVHDFK_dhSgQcMA"
ADMIN_IDS = {6271495905}
STARS_ENABLED = True

# ВСТАВЬ СЮДА ТОКЕНЫ, КОГДА ПОЛУЧИШЬ
PROVIDER_TOKEN = ""
CRYPTO_TOKEN = ""
PLATEGA_TOKEN = ""

DAILY_LIMIT = 3
MIN_LEN, MAX_LEN = 5, 6
MIN_LIQUIDITY = 6
MAX_TRIES = 80
SHOW_TON = True

PACKS = {
    "p5": {"n": 5, "stars": 75, "rub": 99, "usd": 1.0},
    "p15": {"n": 15, "stars": 180, "rub": 249, "usd": 2.5},
    "p50": {"n": 50, "stars": 500, "rub": 699, "usd": 7.0},
}

SUB_PACKS = {
    "sub_2d": {"stars": 40, "rub": 49, "usd": 0.5, "title": "Премиум · 2 дня"},
    "sub_7d": {"stars": 100, "rub": 129, "usd": 1.3, "title": "Премиум · 7 дней"},
    "sub_14d": {"stars": 150, "rub": 199, "usd": 2.0, "title": "Премиум · 14 дней"},
    "sub_30d": {"stars": 250, "rub": 299, "usd": 3.0, "title": "Премиум · 30 дней"},
    "sub_ultra": {"stars": 450, "rub": 499, "usd": 5.0, "title": "Ультра · 30 дней"},
}

# Оценка от $1000
BASE_USD = {3: 250000, 4: 50000, 5: 5000, 6: 1000, 7: 500, 8: 200}
VOWELS = set("aeiouy")
RARE_LETTERS = set("qxzj")

def readability(n: str) -> int:
    score = 10
    if any(c.isdigit() for c in n): score -= 4
    if "_" in n: score -= 3
    worst = run = 1
    for a, b in zip(n, n[1:]):
        if a.isalpha() and b.isalpha() and (a in VOWELS) == (b in VOWELS): run += 1
        else: run = 1
        worst = max(worst, run)
    if worst >= 3: score -= (worst - 2) * 2
    score -= sum(1 for c in n if c in RARE_LETTERS)
    if len(n) > 7: score -= 1
    return max(1, min(10, score))

def liquidity(n: str) -> int:
    base = {3: 10, 4: 9, 5: 8, 6: 7, 7: 5, 8: 4}.get(len(n), 2)
    s = base + (readability(n) - 7) * 0.5
    if any(c.isdigit() for c in n): s -= 2
    if "_" in n: s -= 2
    return max(1, min(10, round(s)))

def price_range_usd(n: str) -> tuple[int, int]:
    base = BASE_USD.get(len(n), 100)
    k = (readability(n) + liquidity(n)) / 20
    mid = base * (0.8 + k) 
    h = int(hashlib.md5(n.encode()).hexdigest()[:4], 16) / 65535
    spread = 0.2 + 0.15 * h
    return int(mid * (1 - spread)), int(mid * (1 + spread))

PREFIXES = ["neo", "pro", "max", "top", "hyper", "cyber", "meta", "ultra", "aero", "vibe", "core", "flow", "star", "tech", "mind", "game", "live", "dark", "light", "fast"]
SUFFIXES = ["ix", "ex", "ly", "ify", "hub", "lab", "zone", "spot", "verse", "wave", "link", "net", "sync", "gram", "ly", "fy", "bit", "byte"]

def gen_name() -> str:
    if random.random() < 0.5:
        p, s = random.choice(PREFIXES), random.choice(SUFFIXES)
        name = p + s
        if len(name) > 7: name = name[:7]
        return name
    else:
        length = random.randint(MIN_LEN, MAX_LEN)
        res = ""
        for i in range(length):
            res += random.choice("bcdfghklmnprstvwz") if i % 2 == 0 else random.choice("aeiou")
        return res

BOT_USERNAME = "bot"
class FloodWaitError(Exception): pass
_session: aiohttp.ClientSession | None = None

async def is_free(name: str) -> bool:
    global _session
    if _session is None: _session = aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"})
    try:
        async with _session.get(f"https://t.me/{name}", timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status == 429: raise FloodWaitError()
            html_text = await r.text()
    except (aiohttp.ClientError, asyncio.TimeoutError): return False
    return "tgme_page_title" not in html_text

async def find_one() -> str | None:
    for _ in range(MAX_TRIES):
        name = gen_name()
        if liquidity(name) < MIN_LIQUIDITY: continue
        if await is_free(name): return name
        await asyncio.sleep(0.6)
    return None

_ton = {"v": 0.0, "t": 0.0}
async def ton_usd() -> float:
    if _ton["v"] and time.time() - _ton["t"] < 300: return _ton["v"]
    url = "https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=usd"
    try:
        async with aiohttp.ClientSession() as s:
            async with s.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                d = await r.json()
                _ton.update(v=float(d["the-open-network"]["usd"]), t=time.time())
    except Exception: pass
    return _ton["v"]

DB = sqlite3.connect("bot.db", check_same_thread=False)
DB.execute("CREATE TABLE IF NOT EXISTS users(uid INTEGER PRIMARY KEY, day TEXT, used INTEGER DEFAULT 0, bonus INTEGER DEFAULT 0)")
DB.execute("CREATE TABLE IF NOT EXISTS orders(ref TEXT PRIMARY KEY, uid INTEGER, method TEXT, amount TEXT, attempts INTEGER, ts TEXT)")
DB.execute("CREATE TABLE IF NOT EXISTS crypto(invoice_id INTEGER PRIMARY KEY, uid INTEGER, key TEXT, done INTEGER DEFAULT 0, ts REAL)")
DB.execute("CREATE TABLE IF NOT EXISTS platega_payments(payment_id TEXT PRIMARY KEY, uid INTEGER, key TEXT, done INTEGER DEFAULT 0, ts REAL)")
DB.commit()

def _row(uid: int):
    r = DB.execute("SELECT day, used, bonus FROM users WHERE uid=?", (uid,)).fetchone()
    return r or ("", 0, 0)

def free_left(uid: int) -> int:
    if uid in ADMIN_IDS: return 999
    day, used, _ = _row(uid)
    if day != str(date.today()): return DAILY_LIMIT
    return max(0, DAILY_LIMIT - used)

def bonus_left(uid: int) -> int: return _row(uid)[2]
def attempts_left(uid: int) -> int: return free_left(uid) + bonus_left(uid)

def use_attempt(uid: int) -> None:
    if uid in ADMIN_IDS: return
    day, used, bonus = _row(uid)
    today = str(date.today())
    if day != today: used = 0
    if used < DAILY_LIMIT: used += 1
    elif bonus > 0: bonus -= 1
    DB.execute("INSERT INTO users(uid, day, used, bonus) VALUES(?,?,?,?) ON CONFLICT(uid) DO UPDATE SET day=excluded.day, used=excluded.used, bonus=excluded.bonus", (uid, today, used, bonus))
    DB.commit()

def add_bonus(uid: int, n: int) -> None:
    day, used, _ = _row(uid)
    DB.execute("INSERT INTO users(uid, day, used, bonus) VALUES(?,?,?,?) ON CONFLICT(uid) DO UPDATE SET bonus = bonus + ?", (uid, day, used, n, n))
    DB.commit()

async def render(name: str, free: bool, uid: int) -> str:
    lo, hi = price_range_usd(name)
    price = f"${lo:,} - ${hi:,}"
    lines = [
        "💎 <b>НИК НАЙДЕН!</b>" if free else "❌ <b>НИК ЗАНЯТ</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"🏷 @<b>{name}</b>",
        "",
        f"📈 Оценка: <b>{price}</b>",
    ]
    if SHOW_TON:
        rate = await ton_usd()
        if rate: lines.append(f"💎 В TON: <b>≈ {lo / rate:,.0f} - {hi / rate:,.0f}</b>")
    
    lines.append(f"🧠 Читаемость: <b>{readability(name)}/10</b>")
    lines.append(f"💧 Ликвидность: <b>{liquidity(name)}/10</b>")
    
    if free:
        lines.append("🟢 Статус: <b>Свободен</b>")
    else:
        lines.append("🔴 Статус: <b>Занят</b>")
        lines.append("")
        lines.append(f"👤 <b>Владелец:</b> @{name}")
        lines.append(f'🔗 <a href="https://t.me/{name}">Перейти в профиль</a>')
        
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    
    if uid not in ADMIN_IDS:
        left_txt = f"{free_left(uid)} из {DAILY_LIMIT}"
        if bonus_left(uid): left_txt += f" (+{bonus_left(uid)} куплено)"
        lines.append(f"📊 Осталось попыток: <b>{left_txt}</b>")
    return "\n".join(lines)

def kb(show_next: bool = True) -> InlineKeyboardMarkup:
    row = []
    if show_next: row.append(InlineKeyboardButton(text="⏭ Пропустить", callback_data="next"))
    row.append(InlineKeyboardButton(text="❌ Закрыть", callback_data="close"))
    return InlineKeyboardMarkup(inline_keyboard=[row])

def buy_kb() -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=f"{p['n']} попыток - {p['rub']} ₽", callback_data=f"pack:{k}")] for k, p in PACKS.items()]
    rows.append([InlineKeyboardButton(text="« Назад", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

# --- ДОБАВЛЕНА КНОПКА FRAGMENT ---
MAIN_MENU = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="🔍 Поиск", callback_data="menu_search"), InlineKeyboardButton(text="💎 Оценить", callback_data="menu_eval")],
        [InlineKeyboardButton(text="📂 Профиль", callback_data="menu_profile"), InlineKeyboardButton(text="👑 Тарифы", callback_data="menu_tariffs")],
        [InlineKeyboardButton(text="💎 Fragment", url="https://fragment.com/"), InlineKeyboardButton(text="⚙️ Помощь", callback_data="menu_stub")]
    ]
)

SEARCH_MENU = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="🚀 Начать поиск", callback_data="start_search")],
        [InlineKeyboardButton(text="📥 Массовый поиск · 5 юзов", callback_data="shop")],
        [InlineKeyboardButton(text="💎 Перейти на Fragment", url="https://fragment.com/")],
        [InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="menu")]
    ]
)

EVAL_MENU = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="menu")]])
NO_ATTEMPTS = "😔 Бесплатные попытки на сегодня закончились.\nЗавтра они обновятся, или купите ещё прямо сейчас:"
FLOOD = "⏳ Telegram временно ограничил проверки. Попробуйте через минуту."
NOT_FOUND = "😕 Подходящий ник не нашёлся. Нажмите «Пропустить», чтобы искать снова."

router = Router()
busy: set[int] = set()
user_states = {}

def get_main_text(uid: int) -> str:
    return (
        f"👋 Добро пожаловать в <b>@{BOT_USERNAME}</b>!\n\n"
        "Твой надежный помощник в поиске редких и дорогих юзернеймов. "
        "Мы анализируем рынок и показываем только лучшие варианты.\n\n"
        f"📊 Твой тариф: <b>Free</b>\n"
        f"🔍 Поисков сегодня: <b>{'∞' if uid in ADMIN_IDS else free_left(uid)} из {DAILY_LIMIT}</b>\n\n"
        "<i>Выбери действие:</i>"
    )

@router.message(Command("start"))
async def cmd_start(m: Message):
    msg = await m.answer("Загрузка...", reply_markup=ReplyKeyboardRemove())
    await msg.edit_text(get_main_text(m.from_user.id), reply_markup=MAIN_MENU)

@router.callback_query(F.data == "menu")
async def cb_menu(c: CallbackQuery):
    user_states.pop(c.from_user.id, None)
    try: await c.message.edit_text(get_main_text(c.from_user.id), reply_markup=MAIN_MENU)
    except Exception: await c.message.answer(get_main_text(c.from_user.id), reply_markup=MAIN_MENU)
    await c.answer()

@router.callback_query(F.data == "menu_search")
async def menu_search(c: CallbackQuery):
    text = (
        "🔍 <b>ПОИСК ЮЗЕРНЕЙМОВ</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "🍃 Мы ищем свободные ники с потенциалом роста и оцениваем их рыночную стоимость.\n\n"
        "💡 <b>Что мы анализируем:</b>\n"
        "• 📈 Прогноз цены (USD / TON)\n"
        "• 💧 Ликвидность и индекс привлекательности\n"
        "• 🧠 Читаемость и брендовый потенциал\n\n"
        f"📊 Твой лимит: <b>{'∞' if c.from_user.id in ADMIN_IDS else free_left(c.from_user.id)} / {DAILY_LIMIT}</b> (на сегодня)\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    await c.message.edit_text(text, reply_markup=SEARCH_MENU)
    await c.answer()

@router.callback_query(F.data == "menu_eval")
async def menu_eval(c: CallbackQuery):
    user_states[c.from_user.id] = "waiting_for_eval"
    await c.message.edit_text("Отправь юзернейм, который оценить.", reply_markup=EVAL_MENU)
    await c.answer()

@router.callback_query(F.data == "menu_profile")
async def menu_profile(c: CallbackQuery):
    text = (
        "👤 <b>Твой профиль</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🆔 ID: <code>{c.from_user.id}</code>\n"
        f"👑 Статус: {'Админ' if c.from_user.id in ADMIN_IDS else 'Free'}\n"
        f"🔍 Доступно поисков: <b>{'∞' if c.from_user.id in ADMIN_IDS else attempts_left(c.from_user.id)}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    await c.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="menu")]]))
    await c.answer()

@router.callback_query(F.data == "menu_tariffs")
async def menu_tariffs(c: CallbackQuery):
    text = "👑 <b>Подписка</b>\n\n📝 Твой тариф: Free\n\nВыбери подходящий тариф для расширения возможностей:"
    rows = []
    for k, p in SUB_PACKS.items():
        emoji = "👑" if "ultra" in k else "💎"
        rows.append([InlineKeyboardButton(text=f"{emoji} {p['title']} · {p['stars']}⭐", callback_data=f"sub:{k}")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад в меню", callback_data="menu")])
    await c.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))
    await c.answer()

@router.callback_query(F.data == "menu_stub")
async def menu_stub(c: CallbackQuery):
    await c.answer("🚧 Этот раздел находится в разработке!", show_alert=True)

@router.callback_query(F.data.in_({"start_search", "next"}))
async def cb_search(c: CallbackQuery):
    async def send(text, markup):
        try:
            if text == "🔎 Ищу ник...": await c.message.edit_text(text, reply_markup=None)
            else: await c.message.edit_text(text, reply_markup=markup)
        except Exception: await c.message.answer(text, reply_markup=markup)
    await c.answer()
    await do_search(c.from_user.id, send)

@router.callback_query(F.data == "close")
async def cb_close(c: CallbackQuery):
    await c.message.delete()
    await c.answer()

async def do_search(uid: int, send):
    if attempts_left(uid) <= 0:
        await send(NO_ATTEMPTS, buy_kb())
        return
    if uid in busy: return
    busy.add(uid)
    try:
        await send("🔎 Ищу ник...", None)
        name = await find_one()
        if not name:
            await send(NOT_FOUND, kb())
            return
        use_attempt(uid)
        await send(await render(name, True, uid), kb())
    except FloodWaitError: await send(FLOOD, kb())
    finally: busy.discard(uid)

# ---------------- ОПЛАТА ----------------
def methods_available() -> list[str]:
    return ["stars", "platega", "crypto"]

def method_kb(key: str, is_sub: bool = False) -> InlineKeyboardMarkup:
    data = SUB_PACKS[key] if is_sub else PACKS[key]
    labels = {
        "stars": f"⭐ Telegram Stars - {data['stars']}",
        "platega": f"💳 СБП/Карта - {data['rub']} ₽",
        "crypto": f"🪙 Крипто (USDT/TON) - ${data['usd']}"
    }
    prefix = "sub_pay" if is_sub else "pay"
    rows = [[InlineKeyboardButton(text=labels[m], callback_data=f"{prefix}:{m}:{key}")] for m in methods_available()]
    rows.append([InlineKeyboardButton(text="« Назад", callback_data="menu_tariffs" if is_sub else "shop")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def credit(uid: int, n: int, ref: str, method: str, amount) -> bool:
    cur = DB.execute("INSERT OR IGNORE INTO orders VALUES(?,?,?,?,?,datetime('now'))", (ref, uid, method, str(amount), n))
    DB.commit()
    if cur.rowcount == 0: return False
    if n > 0: add_bonus(uid, n)
    return True

async def show(c: CallbackQuery, text: str, markup) -> None:
    try: await c.message.edit_text(text, reply_markup=markup)
    except Exception: await c.message.answer(text, reply_markup=markup)

@router.callback_query(F.data == "shop")
async def cb_shop(c: CallbackQuery):
    rows = [[InlineKeyboardButton(text=f"{p['n']} попыток - {p['rub']} ₽", callback_data=f"pack:{k}")] for k, p in PACKS.items()]
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data="menu_search")])
    await show(c, "⭐ Выберите пакет попыток:", InlineKeyboardMarkup(inline_keyboard=rows))
    await c.answer()

@router.callback_query(F.data.startswith("pack:"))
async def cb_pack(c: CallbackQuery):
    key = c.data.split(":", 1)[1]
    if key not in PACKS: return await c.answer("Пакет не найден", show_alert=True)
    await c.answer()
    await show(c, f"Пакет: <b>{PACKS[key]['n']} попыток</b>\nВыберите способ оплаты:", method_kb(key))

@router.callback_query(F.data.startswith("sub:"))
async def cb_sub(c: CallbackQuery):
    key = c.data.split(":", 1)[1]
    if key not in SUB_PACKS: return await c.answer("Тариф не найден", show_alert=True)
    await c.answer()
    await show(c, f"Тариф: <b>{SUB_PACKS[key]['title']}</b>\nВыберите способ оплаты:", method_kb(key, is_sub=True))

@router.callback_query(F.data.startswith("pay:") | F.data.startswith("sub_pay:"))
async def cb_pay(c: CallbackQuery):
    parts = c.data.split(":")
    is_sub = parts[0] == "sub_pay"
    _, method, key = parts
    data_dict = SUB_PACKS if is_sub else PACKS
    if key not in data_dict or method not in methods_available(): return await c.answer("Способ недоступен", show_alert=True)
    p = data_dict[key]
    await c.answer()
    title = p["title"] if is_sub else f"{p['n']} попыток поиска"
    desc = f"Тариф: {p['title']}" if is_sub else f"Пакет из {p['n']} дополнительных попыток поиска ников"
    payload_prefix = "sub_stars" if is_sub else "stars"
    
    if method == "stars":
        await c.message.answer_invoice(title=title, description=desc, payload=f"{payload_prefix}:{key}", provider_token="", currency="XTR", prices=[LabeledPrice(label=title, amount=p["stars"])])
    elif method == "platega":
        if not PLATEGA_TOKEN: return await c.answer("⚠️ Оплата СБП временно недоступна (нет токена).", show_alert=True)
        await platega_start(c, key, is_sub)
    elif method == "crypto":
        if not CRYPTO_TOKEN: return await c.answer("⚠️ Оплата криптой временно недоступна (нет токена).", show_alert=True)
        await crypto_start(c, key, is_sub)

@router.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery): await q.answer(ok=True)

@router.message(F.successful_payment)
async def paid_ok(m: Message):
    p = m.successful_payment
    parts = p.invoice_payload.split(":")
    if len(parts) != 2: return
    method, key = parts
    is_sub = method.startswith("sub_")
    data_dict = SUB_PACKS if is_sub else PACKS
    if key not in data_dict: return
    n = data_dict[key].get("n", 0)
    if credit(m.from_user.id, n, f"{method}:{p.telegram_payment_charge_id}", method, f"{p.total_amount} {p.currency}"):
        text = f"✅ Оплата прошла! Тариф <b>{data_dict[key]['title']}</b> активирован." if is_sub else f"✅ Оплата прошла! Начислено попыток: <b>{n}</b>.\nВсего доступно: <b>{attempts_left(m.from_user.id)}</b>"
        await m.answer(text, reply_markup=MAIN_MENU)

# ---------------- PLATEGA ----------------
PLATEGA_API = "https://api.platega.io/v1" 
async def platega_call(method: str, params: dict):
    headers = {"Authorization": f"Bearer {PLATEGA_TOKEN}", "Content-Type": "application/json"}
    try:
        async with aiohttp.ClientSession() as s:
            async with s.post(f"{PLATEGA_API}/{method}", json=params, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 200: return await r.json()
                return None
    except Exception: return None

async def platega_start(c: CallbackQuery, key: str, is_sub: bool = False):
    p, uid = (SUB_PACKS[key] if is_sub else PACKS[key]), c.from_user.id
    payload = f"{uid}:{key}:{int(is_sub)}"
    res = await platega_call("payments", {"amount": p["rub"], "currency": "RUB", "description": p.get("title", f"Пакет {p['n']} попыток"), "payload": payload, "success_url": "https://t.me/" + BOT_USERNAME})
    if not res or "payment_url" not in res: return await c.message.answer("Ошибка создания счета.")
    payment_id, url = res.get("id"), res["payment_url"]
    DB.execute("INSERT OR IGNORE INTO platega_payments(payment_id, uid, key, done, ts) VALUES(?,?,?,0,?)", (payment_id, uid, key, time.time()))
    DB.commit()
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="💳 Оплатить", url=url)], [InlineKeyboardButton(text="✅ Проверить", callback_data=f"chk_plat:{payment_id}")]])
    await c.message.answer(f"Счёт на <b>{p['rub']} ₽</b>.\nОплатите по кнопке.", reply_markup=markup)

async def settle_platega(bot: Bot, only: str = None) -> int:
    rows = DB.execute("SELECT payment_id, uid, key FROM platega_payments WHERE done=0 AND ts>?", (time.time() - 86400,)).fetchall()
    if only: rows = [r for r in rows if r[0] == only]
    done = 0
    for pay_id, uid, key in rows:
        res = await platega_call(f"payments/{pay_id}", {})
        if res and res.get("status") == "success":
            DB.execute("UPDATE platega_payments SET done=1 WHERE payment_id=?", (pay_id,))
            DB.commit()
            is_sub = key.startswith("sub_")
            data_dict = SUB_PACKS if is_sub else PACKS
            if key not in data_dict: continue
            n = data_dict[key].get("n", 0)
            if credit(uid, n, f"platega:{pay_id}", "platega", data_dict[key]["rub"]):
                done += 1
                txt = f"✅ Оплата получена! Тариф <b>{data_dict[key]['title']}</b> активирован." if is_sub else f"✅ Оплата получена! Начислено попыток: <b>{n}</b>."
                await bot.send_message(uid, txt, reply_markup=MAIN_MENU)
    return done

async def platega_poller(bot: Bot):
    while True:
        await asyncio.sleep(15)
        try: await settle_platega(bot)
        except Exception: pass

@router.callback_query(F.data.startswith("chk_plat:"))
async def cb_check_plat(c: CallbackQuery):
    pay_id = c.data.split(":", 1)[1]
    n = await settle_platega(c.bot, pay_id)
    if n: await c.answer("Оплата найдена!")
    else: await c.answer("Оплата пока не найдена.", show_alert=True)

# ---------------- КРИПТА ----------------
CRYPTO_API = "https://pay.crypt.bot/api"
async def crypto_call(method: str, params: dict):
    try:
        async with aiohttp.ClientSession() as s_:
            async with s_.post(f"{CRYPTO_API}/{method}", json=params, headers={"Crypto-Pay-API-Token": CRYPTO_TOKEN}, timeout=aiohttp.ClientTimeout(total=15)) as r:
                d = await r.json()
        return d.get("result") if d.get("ok") else None
    except Exception: return None

async def crypto_start(c: CallbackQuery, key: str, is_sub: bool = False):
    p, uid = (SUB_PACKS[key] if is_sub else PACKS[key]), c.from_user.id
    inv = await crypto_call("createInvoice", {"currency_type": "fiat", "fiat": "USD", "amount": str(p["usd"]), "accepted_assets": "USDT,TON", "description": p.get("title", f"{p['n']} попыток"), "payload": f"{uid}:{key}:{int(is_sub)}", "expires_in": 3600})
    if not inv: return
    url = inv.get("bot_invoice_url") or inv.get("pay_url")
    DB.execute("INSERT OR IGNORE INTO crypto(invoice_id, uid, key, done, ts) VALUES(?,?,?,0,?)", (inv["invoice_id"], uid, key, time.time()))
    DB.commit()
    markup = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🪙 Оплатить", url=url)], [InlineKeyboardButton(text="✅ Я оплатил", callback_data=f"chk:{inv['invoice_id']}")]])
    await c.message.answer(f"Счёт на <b>${p['usd']}</b>.", reply_markup=markup)

async def settle_crypto(bot: Bot, only: set[int] | None = None) -> int:
    rows = DB.execute("SELECT invoice_id, uid, key FROM crypto WHERE done=0 AND ts>?", (time.time() - 86400,)).fetchall()
    if only: rows = [r for r in rows if r[0] in only]
    res = await crypto_call("getInvoices", {"invoice_ids": ",".join(str(r[0]) for r in rows)})
    if not res: return 0
    items = res["items"] if isinstance(res, dict) else res
    paid = {it["invoice_id"] for it in items if it.get("status") == "paid"}
    done = 0
    for inv, uid, key in rows:
        if inv not in paid: continue
        is_sub = key.startswith("sub_")
        data_dict = SUB_PACKS if is_sub else PACKS
        if key not in data_dict: continue
        DB.execute("UPDATE crypto SET done=1 WHERE invoice_id=?", (inv,))
        DB.commit()
        n = data_dict[key].get("n", 0)
        if credit(uid, n, f"crypto:{inv}", "crypto", data_dict[key]["usd"]):
            done += 1
            txt = f"✅ Оплата получена! Тариф <b>{data_dict[key]['title']}</b> активирован." if is_sub else f"✅ Оплата получена! Начислено попыток: <b>{n}</b>."
            await bot.send_message(uid, txt, reply_markup=MAIN_MENU)
    return done

async def crypto_poller(bot: Bot):
    while True:
        await asyncio.sleep(20)
        try: await settle_crypto(bot)
        except Exception: pass

@router.callback_query(F.data.startswith("chk:"))
async def cb_check(c: CallbackQuery):
    inv = int(c.data.split(":", 1)[1])
    n = await settle_crypto(c.bot, {inv})
    if n: await c.answer("Оплата найдена!")
    else: await c.answer("Оплата пока не найдена.", show_alert=True)

# ---------------- ОБРАБОТКА ТЕКСТА ----------------
USERNAME_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")

@router.message(F.text)
async def check_custom(m: Message):
    if user_states.get(m.from_user.id) == "waiting_for_eval":
        user_states.pop(m.from_user.id)
        match = USERNAME_RE.match(m.text.strip())
        if not match: return await m.answer("❌ Неверный формат.", reply_markup=MAIN_MENU)
        uid = m.from_user.id
        if attempts_left(uid) <= 0: return await m.answer(NO_ATTEMPTS, reply_markup=buy_kb())
        name = match.group(1).lower()
