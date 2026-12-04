"""
Бот поиска свободных юзернеймов с оценкой и ценой.
Ники проверяются через страницу t.me/ник (без второго аккаунта).

Настройки (токен, оплата) лежат в файле bot_config.py рядом с этим файлом.
Установка: pip install aiogram aiohttp
"""
import asyncio
import hashlib
import html
import io
import math
import os
import random
import re
import sqlite3
import time
from datetime import date
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import (BotCommand, CallbackQuery, InlineKeyboardButton,
                           InlineKeyboardMarkup, BufferedInputFile, LabeledPrice, Message,
                           PreCheckoutQuery)

try:
    from PIL import Image, ImageDraw, ImageFont
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

# ---------------- НАСТРОЙКИ ----------------
try:
    import bot_config as C
except ImportError:
    raise SystemExit("Нет файла bot_config.py рядом с echo_bot.py (в папке examples)")

BOT_TOKEN = C.BOT_TOKEN
ADMIN_IDS = set(getattr(C, "ADMIN_IDS", []))
STARS_ENABLED = getattr(C, "STARS_ENABLED", True)
PROVIDER_TOKEN = getattr(C, "PROVIDER_TOKEN", "")   # оплата картой (Telegram Payments)
CRYPTO_TOKEN = getattr(C, "CRYPTO_TOKEN", "")       # Crypto Pay (@CryptoBot)
MANUAL_TEXT = getattr(C, "MANUAL_TEXT", "")         # ручной перевод на карту/СБП
WELCOME_PHOTO = getattr(C, "WELCOME_PHOTO", "")     # картинка для приветствия (ссылка), необязательно

# ---------------- КНОПКИ: цвета и значки ----------------
BUTTONS_STYLED = getattr(C, "BUTTONS_STYLED", True)   # цветные кнопки (синие/зелёные/красные)
BUTTON_ICONS = getattr(C, "BUTTON_ICONS", {})         # необязательно: {"next": "id кастом-эмодзи"}

_STYLE_EXACT = {
    "next": "success", "tariffs": "success", "shop": "success",
    "rate": "primary", "compare": "primary", "tracker": "primary",
    "close": "danger", "howto": "success", "favs": "primary",
}
_STYLE_PREFIX = (
    ("pack:", "success"), ("pay:", "primary"), ("chk:", "primary"), ("paid:", "success"),
    ("adm_ok:", "success"), ("adm_no:", "danger"), ("untrack:", "danger"),
    ("fav:", "primary"), ("favrate:", "primary"), ("favdel:", "danger"), ("trk:", "primary"),
)


def Btn(text: str, callback_data: str | None = None, url: str | None = None) -> InlineKeyboardButton:
    """Кнопка с цветом по типу действия: зелёная - главное, синяя - навигация, красная - закрыть/удалить."""
    style = None
    if url:
        style = "primary"
    elif callback_data:
        style = _STYLE_EXACT.get(callback_data)
        if not style:
            for prefix, st in _STYLE_PREFIX:
                if callback_data.startswith(prefix):
                    style = st
                    break
    extra = {}
    if BUTTONS_STYLED and style:
        extra["style"] = style
    if callback_data and callback_data in BUTTON_ICONS:
        extra["icon_custom_emoji_id"] = BUTTON_ICONS[callback_data]
        text = re.sub(r"^[^\w]+", "", text).strip() or text  # обычный эмодзи не нужен, будет значок
    try:
        return InlineKeyboardButton(text=text, callback_data=callback_data, url=url, **extra)
    except Exception:
        return InlineKeyboardButton(text=text, callback_data=callback_data, url=url)


DAILY_LIMIT = 3        # попыток в сутки на пользователя
MIN_LEN, MAX_LEN = 5, 6  # длина генерируемых ников (до 4 букв - только Fragment)
MIN_LIQUIDITY = 6      # ниже этой ликвидности ники не показываем
MAX_TRIES = 80         # сколько кандидатов проверить за один поиск
SHOW_TON = True        # показывать цену ещё и в TON
SHOW_RANGE = True      # True - показывать диапазон цен, False - одну цифру
TRACK_LIMIT = 3        # сколько ников можно отслеживать одному пользователю
TRACK_INTERVAL = 600   # как часто проверять отслеживаемые ники (секунды)

# Пакеты попыток: n - попыток, stars - цена в ⭐, rub - в рублях, usd - в долларах (крипто)
PACKS = getattr(C, "PACKS", {
    "p5": {"n": 5, "stars": 50, "rub": 99, "usd": 1.0},
    "p15": {"n": 15, "stars": 120, "rub": 249, "usd": 2.5},
    "p50": {"n": 50, "stars": 350, "rub": 699, "usd": 7.0},
})

# Базовая цена (USD) по длине ника - подправьте под рынок
BASE_USD = {3: 120000, 4: 30000, 5: 10000, 6: 600, 7: 200, 8: 60}

# ---------------- ОЦЕНКА ----------------
VOWELS = set("aeiouy")
RARE_LETTERS = set("qxzj")


def readability(n: str) -> int:
    score = 10
    if any(c.isdigit() for c in n):
        score -= 4
    if "_" in n:
        score -= 3
    worst = run = 1
    for a, b in zip(n, n[1:]):
        if a.isalpha() and b.isalpha() and (a in VOWELS) == (b in VOWELS):
            run += 1
        else:
            run = 1
        worst = max(worst, run)
    if worst >= 3:
        score -= (worst - 2) * 2
    score -= sum(1 for c in n if c in RARE_LETTERS)
    if len(n) > 7:
        score -= 1
    return max(1, min(10, score))


def liquidity(n: str) -> int:
    base = {3: 10, 4: 9, 5: 8, 6: 7, 7: 5, 8: 4}.get(len(n), 2)
    s = base + (readability(n) - 7) * 0.5
    if any(c.isdigit() for c in n):
        s -= 2
    if "_" in n:
        s -= 2
    return max(1, min(10, round(s)))


_BUILTIN_WORDS = """
board house music light money power world phone green black white brown happy smile dream magic storm
river ocean cloud earth stone tiger eagle horse snake shark whale panda zebra apple lemon mango peach
grape bread pizza candy sugar honey water juice coffee gold silver king queen prince royal crown sword
shield arrow ghost angel devil demon hero robot space star moon sun planet comet rocket laser pixel game
play win luck fast speed turbo ninja pirate dragon wizard knight castle tower bridge garden forest desert
island beach street market store shop trade crypto token coin chain block wallet bank cash price value
rich elite prime alpha omega delta sigma tango salsa dance party night day time life love peace trust
faith hope fire wolf bear lion wind rain snow ice dark bright blue red pink gray sky wave sand rock leaf
tree rose lotus bloom frost flame blaze spark shine glow neon cyber hack code data link net web app bot
"""
WORDS = set(_BUILTIN_WORDS.split())
try:  # необязательный словарь: файл words.txt рядом с ботом, по слову в строке
    WORDS |= {w.strip().lower() for w in
              Path(__file__).with_name("words.txt").read_text(encoding="utf-8").splitlines() if w.strip()}
except Exception:
    pass


def is_word(n: str) -> bool:
    return n.lower() in WORDS


def rank_of(n: str) -> int:
    base = round((readability(n) + liquidity(n)) / 2)
    base += 2 if is_word(n) else -4
    return max(1, min(10, base))


def potential_stars(n: str) -> int:
    return max(1, min(5, math.ceil(rank_of(n) / 2)))


def rarity_label(n: str) -> str:
    r = rank_of(n)
    if r >= 9:
        return "💎 Легендарный"
    if r >= 7:
        return "🔥 Редкий"
    if r >= 5:
        return "✨ Хороший"
    return "▫️ Обычный"


def price_range_usd(n: str) -> tuple[int, int]:
    base = BASE_USD.get(len(n), 30)
    mid = max(5.0, base * 1.5 * (rank_of(n) / 10) ** 3)
    h = int(hashlib.md5(n.encode()).hexdigest()[:4], 16) / 65535
    spread = 0.25 + 0.15 * h
    return max(1, int(mid * (1 - spread))), max(2, int(mid * (1 + spread)))


# ---------------- ГЕНЕРАЦИЯ ----------------
CONS = "bcdfghklmnprstvwz"
VOW = "aeiou"
PATTERNS = {
    5: ["cvcvc", "cvccv", "ccvcv", "cvvcv"],
    6: ["cvcvcv", "cvccvc", "cvcvcc", "ccvcvc"],
    4: ["cvcv", "cvvc", "ccvc"],
}


def gen_name() -> str:
    length = random.randint(MIN_LEN, MAX_LEN)
    pattern = random.choice(PATTERNS.get(length, PATTERNS[5]))
    return "".join(random.choice(CONS if p == "c" else VOW) for p in pattern)


# ---------------- ПРОВЕРКА НИКА ----------------
BOT_USERNAME = "bot"


class FloodWaitError(Exception):
    """t.me просит притормозить."""


_session: aiohttp.ClientSession | None = None


async def is_free(name: str) -> bool:
    """Свободен, если на t.me/ник нет карточки профиля."""
    global _session
    if _session is None:
        _session = aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"})
    try:
        async with _session.get(
            f"https://t.me/{name}", timeout=aiohttp.ClientTimeout(total=10)
        ) as r:
            if r.status == 429:
                raise FloodWaitError()
            html = await r.text()
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return False
    return "tgme_page_title" not in html


async def find_one() -> str | None:
    for _ in range(MAX_TRIES):
        name = gen_name()
        if liquidity(name) < MIN_LIQUIDITY:
            continue
        if await is_free(name):
            return name
        await asyncio.sleep(0.6)
    return None


# ---------------- КУРС TON ----------------
_ton = {"v": 0.0, "t": 0.0}


RATE_SOURCES = [
    ("https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=usd",
     lambda d: d["the-open-network"]["usd"]),
    ("https://tonapi.io/v2/rates?tokens=ton&currencies=usd",
     lambda d: d["rates"]["TON"]["prices"]["USD"]),
    ("https://api.binance.com/api/v3/ticker/price?symbol=TONUSDT",
     lambda d: d["price"]),
]


async def ton_usd() -> float:
    """Курс TON/USD. Пробует несколько источников, кэш 2 минуты."""
    if _ton["v"] and time.time() - _ton["t"] < 120:
        return _ton["v"]
    async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"}) as sess:
        for url, pick in RATE_SOURCES:
            try:
                async with sess.get(url, timeout=aiohttp.ClientTimeout(total=8)) as r:
                    v = float(pick(await r.json()))
                    if v > 0:
                        _ton.update(v=v, t=time.time())
                        return v
            except Exception:
                continue
    return _ton["v"]  # старый курс, если все источники недоступны


# ---------------- ЛИМИТЫ И БАЛАНС (SQLite) ----------------
DB = sqlite3.connect("bot.db", check_same_thread=False)
DB.execute("CREATE TABLE IF NOT EXISTS users(uid INTEGER PRIMARY KEY, day TEXT, "
           "used INTEGER DEFAULT 0, bonus INTEGER DEFAULT 0)")
DB.execute("CREATE TABLE IF NOT EXISTS orders(ref TEXT PRIMARY KEY, uid INTEGER, "
           "method TEXT, amount TEXT, attempts INTEGER, ts TEXT)")
DB.execute("CREATE TABLE IF NOT EXISTS crypto(invoice_id INTEGER PRIMARY KEY, uid INTEGER, "
           "key TEXT, done INTEGER DEFAULT 0, ts REAL)")
DB.execute("CREATE TABLE IF NOT EXISTS tracker(uid INTEGER, name TEXT, PRIMARY KEY(uid, name))")
DB.execute("CREATE TABLE IF NOT EXISTS fav(uid INTEGER, name TEXT, PRIMARY KEY(uid, name))")
DB.commit()


def _row(uid: int):
    r = DB.execute("SELECT day, used, bonus FROM users WHERE uid=?", (uid,)).fetchone()
    return r or ("", 0, 0)


def free_left(uid: int) -> int:
    if uid in ADMIN_IDS:
        return 999
    day, used, _ = _row(uid)
    if day != str(date.today()):
        return DAILY_LIMIT
    return max(0, DAILY_LIMIT - used)


def bonus_left(uid: int) -> int:
    return _row(uid)[2]


def attempts_left(uid: int) -> int:
    return free_left(uid) + bonus_left(uid)


def use_attempt(uid: int) -> None:
    if uid in ADMIN_IDS:
        return
    day, used, bonus = _row(uid)
    today = str(date.today())
    if day != today:
        used = 0
    if used < DAILY_LIMIT:
        used += 1
    elif bonus > 0:
        bonus -= 1
    DB.execute(
        "INSERT INTO users(uid, day, used, bonus) VALUES(?,?,?,?) "
        "ON CONFLICT(uid) DO UPDATE SET day=excluded.day, used=excluded.used, bonus=excluded.bonus",
        (uid, today, used, bonus),
    )
    DB.commit()


def add_bonus(uid: int, n: int) -> None:
    day, used, _ = _row(uid)
    DB.execute(
        "INSERT INTO users(uid, day, used, bonus) VALUES(?,?,?,?) "
        "ON CONFLICT(uid) DO UPDATE SET bonus = bonus + ?",
        (uid, day, used, n, n),
    )
    DB.commit()


# ---------------- СООБЩЕНИЕ ----------------
# ---------------- СТАТУС НА FRAGMENT ----------------
FRAG_STATUS = {
    "unavailable": "🚫 Юзернейм занят (недоступен на Fragment)",
    "available": "🟢 Доступен на Fragment",
    "on auction": "🔨 Идёт аукцион на Fragment",
    "for sale": "💰 Продаётся на Fragment",
    "sold": "✅ Продан на Fragment",
    "taken": "🔒 Занят",
}
_frag_cache: dict[str, tuple[float, str | None]] = {}


async def fragment_status(name: str) -> str | None:
    hit = _frag_cache.get(name)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    result = None
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": "Mozilla/5.0"}) as sess:
            async with sess.get(f"https://fragment.com/username/{name}",
                                timeout=aiohttp.ClientTimeout(total=8)) as r:
                page = await r.text()
        m_ = re.search(r'tm-section-header-status[^>]*>\s*([^<]+?)\s*<', page)
        if m_:
            raw = m_.group(1).strip()
            result = FRAG_STATUS.get(raw.lower()) or f"ℹ️ {raw}"
    except Exception:
        pass
    _frag_cache[name] = (time.time(), result)
    return result


# ---------------- КАРТОЧКА-КАРТИНКА ----------------
def _star(d, cx, cy, r, filled):
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rad = r if i % 2 == 0 else r * 0.45
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    if filled:
        d.polygon(pts, fill=(255, 196, 0))
    else:
        d.line(pts + [pts[0]], fill=(150, 160, 185), width=3)


def make_card(name: str, price_txt: str, rank: int, stars: int) -> bytes:
    W, H = 1000, 540
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=(int(12 + 10 * t), int(18 + 14 * t), int(38 + 30 * t)))
    d.rounded_rectangle((30, 30, W - 30, H - 30), radius=36, outline=(70, 84, 120), width=3)
    white = (240, 243, 250)
    f_small = ImageFont.load_default(size=30)
    txt = f"RANK {rank}/10"
    w = d.textlength(txt, font=f_small)
    d.rounded_rectangle((W - 60 - w - 40, 55, W - 60, 115), radius=30, outline=(120, 130, 160), width=3)
    d.text((W - 60 - w / 2 - 20, 85), txt, font=f_small, fill=white, anchor="mm")
    d.ellipse((70, 62, 106, 98), outline=white, width=5)
    d.line((100, 92, 120, 112), fill=white, width=6)
    size = 96
    f_big = ImageFont.load_default(size=size)
    while d.textlength("@" + name, font=f_big) > W - 160 and size > 40:
        size -= 6
        f_big = ImageFont.load_default(size=size)
    d.text((W / 2, 205), "@" + name, font=f_big, fill=(255, 255, 255), anchor="mm",
           stroke_width=2, stroke_fill=(255, 255, 255))
    d.line((W / 2 - 170, 275, W / 2 + 170, 275), fill=(90, 100, 130), width=4)
    f_price = ImageFont.load_default(size=70)
    pw = d.textlength(price_txt, font=f_price)
    d.rounded_rectangle((W / 2 - pw / 2 - 50, 305, W / 2 + pw / 2 + 50, 405),
                        radius=50, fill=(10, 50, 38), outline=(40, 220, 140), width=4)
    d.text((W / 2, 355), price_txt, font=f_price, fill=(45, 235, 150), anchor="mm",
           stroke_width=1, stroke_fill=(45, 235, 150))
    for i in range(5):
        _star(d, W / 2 + (i - 2) * 84, 462, 30, i < stars)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ---------------- ТЕКСТ РЕЗУЛЬТАТА ----------------
def _price_parts(name: str):
    lo, hi = price_range_usd(name)
    mid = (lo + hi) // 2
    mid = round(mid, -2) if mid >= 1000 else round(mid, -1)
    return lo, hi, mid


async def render(name: str, free: bool, uid: int) -> str:
    lo, hi, mid = _price_parts(name)
    rank, stars = rank_of(name), potential_stars(name)
    frag = await fragment_status(name)
    if free:
        take = ("🆓 <b>Занять:</b> бесплатно, ник свободен" if len(name) >= 5
                else "🆓 <b>Занять:</b> только через Fragment")
    else:
        take = "🔒 <b>Занять:</b> недоступно, ник занят"
    price_line = f"${lo:,} – ${hi:,}" if SHOW_RANGE else f"≈ ${mid:,}"
    lines = [
        "✅ <b>НИК НАЙДЕН!</b>" if free else "❌ <b>НИК ЗАНЯТ</b>",
        "",
        "🔻 <b>Статус на Fragment</b>",
        frag or "ℹ️ Нет данных с Fragment",
        "",
        f"📈 <b>Оценка юзернейма</b> @{name}",
        "",
        "💲 <b>Ориентировочная стоимость:</b>",
        price_line,
    ]
    if SHOW_TON:
        rate = await ton_usd()
        if rate:
            ton = f"{lo / rate:,.0f} – {hi / rate:,.0f}" if SHOW_RANGE else f"{mid / rate:,.0f}"
            lines.append(f"≈ {ton} TON (1 TON = ${rate:,.2f})")
    kind = ("реальное слово" if is_word(name)
            else "с цифрами/подчёркиванием" if any(c.isdigit() or c == "_" for c in name)
            else "выдуманное слово")
    lines += [
        take,
        "🏷 Сейчас не продаётся" if not frag or "Продаётся" not in frag else "🏷 Выставлен на продажу",
        f"💎 <b>Ранг:</b> {'▰' * rank}{'▱' * (10 - rank)} {rank}/10",
        f"⭐ <b>Потенциал:</b> {'★' * stars}{'☆' * (5 - stars)}",
        "",
        f"🎖 Редкость: {rarity_label(name)}",
        f"🔤 Тип: {kind} · длина {len(name)}",
        f"👁 Читабельность {readability(name)}/10 · 💧 Ликвидность {liquidity(name)}/10",
        "",
    ]
    if uid in ADMIN_IDS:
        left_txt = "∞"
    else:
        left_txt = f"{free_left(uid)} из {DAILY_LIMIT}"
        if bonus_left(uid):
            left_txt += f" (+{bonus_left(uid)} куплено)"
    lines.append(f"⭐ @{BOT_USERNAME} · попыток: {left_txt}")
    return "\n".join(lines)


async def send_card(target: Message, name: str, free: bool, uid: int, show_next: bool) -> None:
    text = await render(name, free, uid)
    frag = await fragment_status(name)
    listed = frag is not None and frag not in (FRAG_STATUS["unavailable"], FRAG_STATUS["taken"])
    markup = kb(show_next=show_next, name=name, free=free, fragment=listed)
    if HAVE_PIL:
        try:
            lo, hi, mid = _price_parts(name)
            label = f"${lo:,}-${hi:,}" if SHOW_RANGE else f"${mid:,}"
            png = await asyncio.to_thread(make_card, name, label, rank_of(name), potential_stars(name))
            await target.answer_photo(BufferedInputFile(png, filename=f"{name}.png"),
                                      caption=text, reply_markup=markup)
            return
        except Exception as e:
            print("card error:", e, flush=True)
    await target.answer(text, reply_markup=markup)


def share_url(name: str, free: bool = True) -> str:
    bot_link = f"https://t.me/{BOT_USERNAME}"
    return ("https://t.me/share/url?url=" + quote(bot_link)
            + "&text=" + quote((f"Нашёл свободный ник @{name}" if free else f"Проверил ник @{name}") + f" через @{BOT_USERNAME}"))


def kb(show_next: bool = True, name: str | None = None, free: bool = True,
       fragment: bool = False) -> InlineKeyboardMarkup:
    rows = []
    if name:
        first = [Btn(text="✅ Как занять" if free else "📍 Следить",
                     callback_data="howto" if free else f"trk:{name}"),
                 Btn(text="⭐ В избранное", callback_data=f"fav:{name}")]
        rows.append(first)
        second = [Btn(text="📤 Поделиться", url=share_url(name, free))]
        if fragment:  # кнопка Fragment только если ник реально выставлен там
            second.append(Btn(text="🔎 Fragment", url=f"https://fragment.com/username/{name}"))
        rows.append(second)
    row = []
    if show_next:
        row.append(Btn(text="⏭ Пропустить", callback_data="next"))
    row.append(Btn(text="✖️ Закрыть", callback_data="close"))
    rows.append(row)
    rows.append([Btn(text="🏠 Меню", callback_data="menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def buy_kb() -> InlineKeyboardMarkup:
    rows = [
        [Btn(text=f"⭐ {p['n']} попыток · {p['rub']} ₽", callback_data=f"pack:{k}")]
        for k, p in PACKS.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


START_KB = InlineKeyboardMarkup(
    inline_keyboard=[
        [Btn(text="📋 Оценить", callback_data="rate"),
         Btn(text="🔍 Поиск", callback_data="next")],
        [Btn(text="⚖️ Сравнение", callback_data="compare"),
         Btn(text="📍 Трекер", callback_data="tracker")],
        [Btn(text="⭐ Избранное", callback_data="favs"),
         Btn(text="👤 Профиль", callback_data="profile")],
        [Btn(text="💎 Тарифы", callback_data="tariffs")],
    ]
)

NO_ATTEMPTS = "😔 Бесплатные попытки на сегодня закончились.\nЗавтра они обновятся, или купите ещё прямо сейчас:"
FLOOD = "⏳ Telegram временно ограничил проверки. Попробуйте через минуту."
NOT_FOUND = "😕 Подходящий ник не нашёлся. Нажмите «Пропустить», чтобы искать снова."

# ---------------- ХЕНДЛЕРЫ ----------------
router = Router()
busy: set[int] = set()


WELCOME = ("👋 <b>Добро пожаловать!</b>\n"
           "Я ищу свободные редкие юзернеймы и оцениваю их.\n\n"
           "Нажмите на кнопку для продолжения")


@router.message(Command("start"))
async def cmd_start(m: Message):
    mode.pop(m.from_user.id, None)
    if WELCOME_PHOTO:
        try:
            await m.answer_photo(WELCOME_PHOTO, caption=WELCOME, reply_markup=START_KB)
            return
        except Exception:
            pass
    await m.answer(WELCOME, reply_markup=START_KB)


async def do_search(uid: int, status: Message, temp: bool = True):
    """status - сообщение «Ищу ник...», результат отправляется карточкой."""
    if attempts_left(uid) <= 0:
        await status.edit_text(NO_ATTEMPTS, reply_markup=buy_kb())
        return
    if uid in busy:
        if temp:
            try:
                await status.delete()
            except Exception:
                pass
        return
    busy.add(uid)
    try:
        await status.edit_text("🔎 Ищу ник...")
        name = await find_one()
        if not name:
            await status.edit_text(NOT_FOUND, reply_markup=kb())
            return
        use_attempt(uid)
        try:
            await status.delete()
        except Exception:
            pass
        await send_card(status, name, True, uid, True)
    except FloodWaitError:
        await status.edit_text(FLOOD, reply_markup=kb())
    finally:
        busy.discard(uid)


@router.message(Command("search"))
async def cmd_search(m: Message):
    status = await m.answer("🔎 Ищу ник...")
    await do_search(m.from_user.id, status, temp=True)


@router.callback_query(F.data == "next")
async def cb_next(c: CallbackQuery):
    await c.answer()
    msg, temp = c.message, False
    if msg.photo:  # карточка-картинка не редактируется как текст
        try:
            await msg.delete()
        except Exception:
            pass
        msg, temp = await msg.answer("🔎 Ищу ник..."), True
    await do_search(c.from_user.id, msg, temp)


@router.callback_query(F.data == "close")
async def cb_close(c: CallbackQuery):
    await c.message.delete()
    await c.answer()


# ---------------- ОПЛАТА ----------------
def methods_available() -> list[str]:
    m = []
    if STARS_ENABLED:
        m.append("stars")
    if PROVIDER_TOKEN:
        m.append("card")
    if CRYPTO_TOKEN:
        m.append("crypto")
    if MANUAL_TEXT and ADMIN_IDS:
        m.append("manual")
    return m


def method_kb(key: str) -> InlineKeyboardMarkup:
    p = PACKS[key]
    labels = {
        "stars": f"⭐ Telegram Stars - {p['stars']}",
        "card": f"💳 Картой - {p['rub']} ₽",
        "crypto": f"🪙 Крипто (USDT/TON) - ${p['usd']}",
        "manual": f"🏦 Переводом - {p['rub']} ₽",
    }
    rows = [[Btn(text=labels[m], callback_data=f"pay:{m}:{key}")]
            for m in methods_available()]
    rows.append([Btn(text="◀️ Назад", callback_data="shop")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def credit(uid: int, n: int, ref: str, method: str, amount) -> bool:
    """Начисляет попытки один раз на каждый ref. False - уже начислено."""
    cur = DB.execute(
        "INSERT OR IGNORE INTO orders VALUES(?,?,?,?,?,datetime('now'))",
        (ref, uid, method, str(amount), n),
    )
    DB.commit()
    if cur.rowcount == 0:
        return False
    add_bonus(uid, n)
    return True


async def show(c: CallbackQuery, text: str, markup) -> None:
    try:
        await c.message.edit_text(text, reply_markup=markup)
    except Exception:
        await c.message.answer(text, reply_markup=markup)


@router.message(Command("buy"))
async def cmd_buy(m: Message):
    await m.answer("⭐ Выберите пакет попыток:", reply_markup=buy_kb())


@router.callback_query(F.data == "shop")
async def cb_shop(c: CallbackQuery):
    await c.answer()
    await show(c, "⭐ Выберите пакет попыток:", buy_kb())


@router.callback_query(F.data.startswith("pack:"))
async def cb_pack(c: CallbackQuery):
    key = c.data.split(":", 1)[1]
    if key not in PACKS:
        await c.answer("Пакет не найден", show_alert=True)
        return
    await c.answer()
    await show(c, f"Пакет: <b>{PACKS[key]['n']} попыток</b>\nВыберите способ оплаты:", method_kb(key))


@router.callback_query(F.data.startswith("pay:"))
async def cb_pay(c: CallbackQuery):
    _, method, key = c.data.split(":")
    if key not in PACKS or method not in methods_available():
        await c.answer("Способ недоступен", show_alert=True)
        return
    p = PACKS[key]
    await c.answer()
    title = f"{p['n']} попыток поиска"
    desc = f"Пакет из {p['n']} дополнительных попыток поиска ников"
    if method == "stars":
        await c.message.answer_invoice(
            title=title, description=desc, payload=f"stars:{key}", provider_token="",
            currency="XTR", prices=[LabeledPrice(label=title, amount=p["stars"])],
        )
    elif method == "card":
        await c.message.answer_invoice(
            title=title, description=desc, payload=f"card:{key}", provider_token=PROVIDER_TOKEN,
            currency="RUB", prices=[LabeledPrice(label=title, amount=int(p["rub"] * 100))],
        )
    elif method == "crypto":
        await crypto_start(c, key)
    elif method == "manual":
        await manual_start(c, key)


@router.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    await q.answer(ok=True)


@router.message(F.successful_payment)
async def paid_ok(m: Message):
    p = m.successful_payment
    method, _, key = p.invoice_payload.partition(":")
    if key not in PACKS:
        return
    n = PACKS[key]["n"]
    amount = f"{p.total_amount} {p.currency}"
    if credit(m.from_user.id, n, f"{method}:{p.telegram_payment_charge_id}", method, amount):
        await m.answer(
            f"✅ Оплата прошла! Начислено попыток: <b>{n}</b>.\n"
            f"Всего доступно: <b>{attempts_left(m.from_user.id)}</b>",
            reply_markup=START_KB,
        )


# --- Крипто (Crypto Pay / @CryptoBot)
CRYPTO_API = "https://pay.crypt.bot/api"


async def crypto_call(method: str, params: dict):
    try:
        async with aiohttp.ClientSession() as s_:
            async with s_.post(
                f"{CRYPTO_API}/{method}", json=params,
                headers={"Crypto-Pay-API-Token": CRYPTO_TOKEN},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as r:
                d = await r.json()
        return d.get("result") if d.get("ok") else None
    except Exception as e:
        print("crypto error:", e, flush=True)
        return None


async def crypto_start(c: CallbackQuery, key: str):
    p, uid = PACKS[key], c.from_user.id
    inv = await crypto_call("createInvoice", {
        "currency_type": "fiat", "fiat": "USD", "amount": str(p["usd"]),
        "accepted_assets": "USDT,TON", "description": f"{p['n']} попыток поиска",
        "payload": f"{uid}:{key}", "expires_in": 3600,
    })
    if not inv:
        await c.message.answer("Не удалось создать счёт, попробуйте позже.")
        return
    url = inv.get("bot_invoice_url") or inv.get("pay_url")
    DB.execute("INSERT OR IGNORE INTO crypto(invoice_id, uid, key, done, ts) VALUES(?,?,?,0,?)",
               (inv["invoice_id"], uid, key, time.time()))
    DB.commit()
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="🪙 Оплатить", url=url)],
        [Btn(text="✅ Я оплатил", callback_data=f"chk:{inv['invoice_id']}")],
    ])
    await c.message.answer(
        f"Счёт на <b>${p['usd']}</b> ({p['n']} попыток). Оплатите по кнопке, "
        "попытки начислятся автоматически в течение минуты.", reply_markup=markup)


async def settle_crypto(bot: Bot, only: set[int] | None = None) -> int:
    rows = DB.execute("SELECT invoice_id, uid, key FROM crypto WHERE done=0 AND ts>?",
                      (time.time() - 86400,)).fetchall()
    if only:
        rows = [r for r in rows if r[0] in only]
    if not rows:
        return 0
    res = await crypto_call("getInvoices", {"invoice_ids": ",".join(str(r[0]) for r in rows)})
    if not res:
        return 0
    items = res["items"] if isinstance(res, dict) else res
    paid = {it["invoice_id"] for it in items if it.get("status") == "paid"}
    done = 0
    for inv, uid, key in rows:
        if inv not in paid or key not in PACKS:
            continue
        DB.execute("UPDATE crypto SET done=1 WHERE invoice_id=?", (inv,))
        DB.commit()
        if credit(uid, PACKS[key]["n"], f"crypto:{inv}", "crypto", PACKS[key]["usd"]):
            done += 1
            await bot.send_message(
                uid, f"✅ Оплата получена! Начислено попыток: <b>{PACKS[key]['n']}</b>.\n"
                     f"Всего доступно: <b>{attempts_left(uid)}</b>", reply_markup=START_KB)
    return done


async def crypto_poller(bot: Bot):
    while True:
        await asyncio.sleep(20)
        try:
            await settle_crypto(bot)
        except Exception as e:
            print("crypto poll error:", e, flush=True)


@router.callback_query(F.data.startswith("chk:"))
async def cb_check(c: CallbackQuery):
    inv = int(c.data.split(":", 1)[1])
    n = await settle_crypto(c.bot, {inv})
    if n:
        await c.answer("Оплата найдена!")
    else:
        await c.answer("Оплата пока не найдена. Подождите минуту и нажмите снова.", show_alert=True)


# --- Ручной перевод (карта/СБП), подтверждает админ
_last_claim: dict[int, float] = {}


async def manual_start(c: CallbackQuery, key: str):
    p = PACKS[key]
    text = (MANUAL_TEXT.replace("{rub}", str(p["rub"])).replace("{n}", str(p["n"]))
            .replace("{uid}", str(c.from_user.id)))
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [Btn(text="✅ Я оплатил", callback_data=f"paid:{key}")]])
    await c.message.answer(
        text + "\n\nПосле перевода нажмите «Я оплатил», попытки начислят после проверки.",
        reply_markup=markup)


@router.callback_query(F.data.startswith("paid:"))
async def cb_claim(c: CallbackQuery):
    key = c.data.split(":", 1)[1]
    u = c.from_user
    if key not in PACKS or not ADMIN_IDS:
        await c.answer("Недоступно", show_alert=True)
        return
    if time.time() - _last_claim.get(u.id, 0) < 60:
        await c.answer("Заявка уже отправлена, подождите.", show_alert=True)
        return
    _last_claim[u.id] = time.time()
    p, rid = PACKS[key], int(time.time())
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        Btn(text="✅ Начислить", callback_data=f"adm_ok:{u.id}:{key}:{rid}"),
        Btn(text="❌ Отклонить", callback_data=f"adm_no:{u.id}:{rid}"),
    ]])
    uname = f"@{u.username}" if u.username else "без юзернейма"
    text = (f"💰 Заявка на оплату\n{html.escape(u.full_name)} ({uname})\n"
            f"ID: <code>{u.id}</code>\nПакет: {p['n']} попыток, {p['rub']} ₽")
    for a in ADMIN_IDS:
        try:
            await c.bot.send_message(a, text, reply_markup=markup)
        except Exception:
            pass
    await c.answer("Заявка отправлена, ждите подтверждения.", show_alert=True)


@router.callback_query(F.data.startswith("adm_ok:"))
async def adm_ok(c: CallbackQuery):
    if c.from_user.id not in ADMIN_IDS:
        await c.answer("Нет доступа", show_alert=True)
        return
    _, uid, key, rid = c.data.split(":")
    uid = int(uid)
    if key not in PACKS:
        await c.answer("Пакет не найден", show_alert=True)
        return
    p = PACKS[key]
    if credit(uid, p["n"], f"manual:{uid}:{rid}", "manual", p["rub"]):
        await c.message.edit_text(c.message.html_text + "\n\n✅ Начислено")
        await c.bot.send_message(
            uid, f"✅ Оплата подтверждена! Начислено попыток: <b>{p['n']}</b>.\n"
                 f"Всего доступно: <b>{attempts_left(uid)}</b>", reply_markup=START_KB)
    else:
        await c.message.edit_text(c.message.html_text + "\n\n⚠️ Уже начислено")
    await c.answer()


@router.callback_query(F.data.startswith("adm_no:"))
async def adm_no(c: CallbackQuery):
    if c.from_user.id not in ADMIN_IDS:
        await c.answer("Нет доступа", show_alert=True)
        return
    uid = int(c.data.split(":")[1])
    await c.message.edit_text(c.message.html_text + "\n\n❌ Отклонено")
    await c.bot.send_message(uid, "❌ Оплата не подтверждена. Если это ошибка, напишите администратору.")
    await c.answer()


# ---------------- МЕНЮ: оценка, сравнение, трекер, профиль, тарифы ----------------
USERNAME_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")
NAME_RE = re.compile(r"@?([A-Za-z][A-Za-z0-9_]{3,31})")

mode: dict[int, tuple[str, float]] = {}


def set_mode(uid: int, name: str) -> None:
    mode[uid] = (name, time.time())


def get_mode(uid: int) -> str | None:
    v = mode.get(uid)
    if v and time.time() - v[1] < 300:
        return v[0]
    mode.pop(uid, None)
    return None


def menu_back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[Btn(text="🏠 В меню", callback_data="menu")]])


def mid_price(n: str) -> int:
    lo, hi = price_range_usd(n)
    mid = (lo + hi) // 2
    return round(mid, -2) if mid >= 1000 else round(mid, -1)


@router.callback_query(F.data == "menu")
async def cb_menu(c: CallbackQuery):
    mode.pop(c.from_user.id, None)
    await c.answer()
    await show(c, WELCOME, START_KB)


# --- Оценить
@router.callback_query(F.data == "rate")
async def cb_rate(c: CallbackQuery):
    set_mode(c.from_user.id, "rate")
    await c.answer()
    await show(c, "📋 <b>Оценка ника</b>\n\nОтправьте ник, например <code>board</code>. "
                  "Я проверю, свободен ли он, и оценю его.", menu_back_kb())


async def rate_username(m: Message, name: str, uid: int | None = None):
    uid = uid or m.from_user.id
    if attempts_left(uid) <= 0:
        await m.answer(NO_ATTEMPTS, reply_markup=buy_kb())
        return
    try:
        free = await is_free(name)
    except FloodWaitError:
        await m.answer(FLOOD)
        return
    use_attempt(uid)
    await send_card(m, name, free, uid, False)


# --- Сравнение
@router.callback_query(F.data == "compare")
async def cb_compare(c: CallbackQuery):
    set_mode(c.from_user.id, "compare")
    await c.answer()
    await show(c, "⚖️ <b>Сравнение</b>\n\nОтправьте два ника через пробел, например: "
                  "<code>board jiqave</code>", menu_back_kb())


def compare_text(a: str, b: str) -> str:
    def block(n: str) -> str:
        return (f"<b>@{n}</b>\n├ Читабельность - <b>{readability(n)}/10</b>\n"
                f"├ Ликвидность - <b>{liquidity(n)}/10</b>\n"
                f"└ Цена - <b>≈ ${mid_price(n):,}</b>")

    def score(n: str):
        return (readability(n) + liquidity(n), mid_price(n))

    best = a if score(a) >= score(b) else b
    return f"⚖️ <b>Сравнение</b>\n\n{block(a)}\n\n{block(b)}\n\n🏆 Лучше: <b>@{best}</b>"


# --- Трекер
def tracked(uid: int) -> list[str]:
    return [r[0] for r in DB.execute("SELECT name FROM tracker WHERE uid=?", (uid,))]


def tracker_view(uid: int):
    names = tracked(uid)
    lim = "∞" if uid in ADMIN_IDS else str(TRACK_LIMIT)
    text = "📍 <b>Трекер</b>\nЯ сообщу, когда занятый ник освободится.\n\n"
    text += ("Вы следите за: " + ", ".join("@" + n for n in names)
             if names else "Пока вы ни за чем не следите.")
    text += f"\nЗанято слотов: {len(names)}/{lim}\n\nОтправьте ник, чтобы добавить."
    rows = [[Btn(text=f"❌ @{n}", callback_data=f"untrack:{n}")] for n in names]
    rows.append([Btn(text="🏠 В меню", callback_data="menu")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "tracker")
async def cb_tracker(c: CallbackQuery):
    set_mode(c.from_user.id, "track")
    await c.answer()
    text, markup = tracker_view(c.from_user.id)
    await show(c, text, markup)


@router.callback_query(F.data.startswith("untrack:"))
async def cb_untrack(c: CallbackQuery):
    name = c.data.split(":", 1)[1]
    DB.execute("DELETE FROM tracker WHERE uid=? AND name=?", (c.from_user.id, name))
    DB.commit()
    await c.answer("Удалено")
    text, markup = tracker_view(c.from_user.id)
    await show(c, text, markup)


async def track_add(m: Message, name: str, uid: int | None = None):
    uid = uid or m.from_user.id
    if uid not in ADMIN_IDS and len(tracked(uid)) >= TRACK_LIMIT:
        await m.answer(f"Лимит трекера: {TRACK_LIMIT}. Удалите один ник в разделе «Трекер».",
                       reply_markup=menu_back_kb())
        return
    try:
        free = await is_free(name)
    except FloodWaitError:
        await m.answer(FLOOD)
        return
    if free:
        await m.answer(f"🟢 @{name} уже свободен! Можно занимать.",
                       reply_markup=kb(show_next=False, name=name))
        return
    DB.execute("INSERT OR IGNORE INTO tracker VALUES(?,?)", (uid, name))
    DB.commit()
    await m.answer(f"📍 Слежу за @{name}. Сообщу, когда освободится.", reply_markup=menu_back_kb())


async def tracker_loop(bot: Bot):
    while True:
        await asyncio.sleep(TRACK_INTERVAL)
        try:
            for (name,) in DB.execute("SELECT DISTINCT name FROM tracker").fetchall():
                if await is_free(name):
                    await asyncio.sleep(3)
                    if not await is_free(name):  # подтверждаем, чтобы не было ложных срабатываний
                        continue
                    users = DB.execute("SELECT uid FROM tracker WHERE name=?", (name,)).fetchall()
                    DB.execute("DELETE FROM tracker WHERE name=?", (name,))
                    DB.commit()
                    for (uid,) in users:
                        try:
                            await bot.send_message(
                                uid, f"📍 Ник @{name} освободился! Успейте занять.",
                                reply_markup=kb(show_next=False, name=name))
                        except Exception:
                            pass
                await asyncio.sleep(1)
        except FloodWaitError:
            await asyncio.sleep(60)
        except Exception as e:
            print("tracker error:", e, flush=True)


# --- Избранное и подсказки под результатом
FAV_LIMIT = 30


def favs(uid: int) -> list[str]:
    return [r[0] for r in DB.execute("SELECT name FROM fav WHERE uid=?", (uid,))]


def favs_view(uid: int):
    names = favs(uid)
    text = "⭐ <b>Избранное</b>\n\n" + (
        "\n".join(f"• @{n}" for n in names) if names
        else "Пока пусто. Нажмите «⭐ В избранное» под найденным ником.")
    rows = [[Btn(text=f"📋 @{n}", callback_data=f"favrate:{n}"),
             Btn(text="❌", callback_data=f"favdel:{n}")] for n in names]
    rows.append([Btn(text="🏠 В меню", callback_data="menu")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("fav:"))
async def cb_fav(c: CallbackQuery):
    name, uid = c.data.split(":", 1)[1], c.from_user.id
    if name in favs(uid):
        await c.answer("Уже в избранном")
        return
    if len(favs(uid)) >= FAV_LIMIT:
        await c.answer(f"Лимит избранного: {FAV_LIMIT}", show_alert=True)
        return
    DB.execute("INSERT OR IGNORE INTO fav VALUES(?,?)", (uid, name))
    DB.commit()
    await c.answer("⭐ Добавлено в избранное")


@router.callback_query(F.data == "favs")
async def cb_favs(c: CallbackQuery):
    await c.answer()
    text, markup = favs_view(c.from_user.id)
    await show(c, text, markup)


@router.callback_query(F.data.startswith("favdel:"))
async def cb_favdel(c: CallbackQuery):
    DB.execute("DELETE FROM fav WHERE uid=? AND name=?", (c.from_user.id, c.data.split(":", 1)[1]))
    DB.commit()
    await c.answer("Удалено")
    text, markup = favs_view(c.from_user.id)
    await show(c, text, markup)


@router.callback_query(F.data.startswith("favrate:"))
async def cb_favrate(c: CallbackQuery):
    await c.answer()
    await rate_username(c.message, c.data.split(":", 1)[1], c.from_user.id)


@router.callback_query(F.data == "howto")
async def cb_howto(c: CallbackQuery):
    await c.answer("Откройте Telegram → Настройки → Изменить профиль → Имя пользователя, "
                   "впишите ник и сохраните. Для свободного ника это бесплатно. Торопитесь: "
                   "его может занять кто-то другой.", show_alert=True)


@router.callback_query(F.data.startswith("trk:"))
async def cb_trk(c: CallbackQuery):
    await c.answer()
    await track_add(c.message, c.data.split(":", 1)[1], c.from_user.id)


# --- Профиль
def profile_text(uid: int) -> str:
    if uid in ADMIN_IDS:
        att = "∞"
    else:
        att = f"{free_left(uid)} из {DAILY_LIMIT}"
        if bonus_left(uid):
            att += f" (+{bonus_left(uid)} куплено)"
    return (f"👤 <b>Профиль</b>\n\nID: <code>{uid}</code>\n"
            f"Попыток сегодня: <b>{att}</b>\nВ трекере: <b>{len(tracked(uid))}</b>")


PROFILE_KB = InlineKeyboardMarkup(inline_keyboard=[
    [Btn(text="⭐ Купить попытки", callback_data="tariffs")],
    [Btn(text="🏠 В меню", callback_data="menu")],
])


@router.message(Command("profile"))
async def cmd_profile(m: Message):
    await m.answer(profile_text(m.from_user.id), reply_markup=PROFILE_KB)


@router.callback_query(F.data == "profile")
async def cb_profile(c: CallbackQuery):
    await c.answer()
    await show(c, profile_text(c.from_user.id), PROFILE_KB)


# --- Тарифы
@router.callback_query(F.data == "tariffs")
async def cb_tariffs(c: CallbackQuery):
    lines = ["💎 <b>Тарифы</b>", "", f"Бесплатно: {DAILY_LIMIT} попытки в сутки.",
             "Дополнительные пакеты:", ""]
    for p in PACKS.values():
        lines.append(f"• {p['n']} попыток - {p['rub']} ₽ / {p['stars']} ⭐ / ${p['usd']}")
    rows = list(buy_kb().inline_keyboard) + [
        [Btn(text="🏠 В меню", callback_data="menu")]]
    await c.answer()
    await show(c, "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows))


# --- Получение id премиум-эмодзи для значков на кнопках
ICON_KEYS = [("rate", "Оценить"), ("next", "Поиск / Пропустить"), ("compare", "Сравнение"),
             ("tracker", "Трекер"), ("profile", "Профиль"), ("tariffs", "Тарифы"),
             ("close", "Закрыть"), ("menu", "Меню"), ("favs", "Избранное")]


async def reply_emoji_ids(m: Message) -> bool:
    ents = [e for e in (m.entities or []) if e.type == "custom_emoji"]
    if not ents:
        return False
    ids = [e.custom_emoji_id for e in ents]
    pairs = list(zip([k for k, _ in ICON_KEYS], ids))
    body = ", ".join(f'"{k}": "{i}"' for k, i in pairs)
    lines = [f"🆔 Нашёл премиум-эмодзи: <b>{len(ids)}</b>", ""]
    for n, i in enumerate(ids, 1):
        label = ICON_KEYS[n - 1][1] if n <= len(ICON_KEYS) else "(лишний)"
        lines.append(f"{n}. {label}: <code>{i}</code>")
    lines += ["", "Вставьте эту строку в bot_config.py и перезапустите бота:", "",
              f"<code>BUTTON_ICONS = {{{body}}}</code>"]
    await m.answer("\n".join(lines))
    return True


# --- Любой текст
@router.message(F.text)
async def on_text(m: Message):
    if await reply_emoji_ids(m):
        return
    uid, text = m.from_user.id, m.text.strip()
    md = get_mode(uid)
    if md == "compare":
        names = [n.lower() for n in NAME_RE.findall(text)]
        if len(names) != 2 or names[0] == names[1]:
            await m.answer("Нужны два разных ника через пробел, например: <code>board jiqave</code>")
            return
        mode.pop(uid, None)
        await m.answer(compare_text(*names), reply_markup=menu_back_kb())
        return
    match = USERNAME_RE.match(text)
    if not match:
        if md in ("rate", "track"):
            await m.answer("Не похоже на ник. Он должен начинаться с буквы, длина от 4 символов, "
                           "только латиница, цифры и «_».")
        return
    name = match.group(1).lower()
    mode.pop(uid, None)
    if md == "track":
        await track_add(m, name)
    else:
        await rate_username(m, name)


# ---------------- ЗАПУСК ----------------
async def main():
    global BOT_USERNAME
    print("Запускаюсь...", flush=True)
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    BOT_USERNAME = (await bot.get_me()).username
    print(f"✅ БОТ ЗАПУЩЕН: @{BOT_USERNAME}", flush=True)
    dp = Dispatcher()
    dp.include_router(router)
    if CRYPTO_TOKEN:
        asyncio.create_task(crypto_poller(bot))
    asyncio.create_task(tracker_loop(bot))
    await bot.set_my_commands([
        BotCommand(command="start", description="Меню"),
        BotCommand(command="search", description="Найти свободный ник"),
        BotCommand(command="profile", description="Профиль и попытки"),
        BotCommand(command="buy", description="Купить попытки"),
    ])
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
