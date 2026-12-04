#!/usr/bin/env python3
"""DANIL IRBIS 2.0.
Один файл, два контейнера:  ROLE=main (поиск, анализ, ИИ, озвучка)  |  ROLE=publisher (публикация в TikTok).
Связь между ботами — через приватный Telegram-канал (LINK_CHAT_ID)."""
import asyncio
import contextlib
import html
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import time
import wave
import struct
import random
import hashlib
import hmac
from datetime import datetime
from logging.handlers import RotatingFileHandler
from urllib.parse import quote, parse_qsl

import aiohttp
import aiohttp.web
import aiosqlite
import edge_tts
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (BufferedInputFile, CallbackQuery, FSInputFile,
                           InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo)
from dotenv import load_dotenv
from PIL import Image, ImageDraw, ImageFont, ImageOps

load_dotenv()  # переменные Bothost имеют приоритет над .env

# ───────────────────────── КОНФИГ ─────────────────────────
ROLE = os.getenv("ROLE", "main").strip().lower()
BOT_TOKEN = os.getenv("BOT_TOKEN_PUBLISHER" if ROLE == "publisher" else "BOT_TOKEN_MAIN", "").strip() \
    or os.getenv("BOT_TOKEN", "").strip()


def _int(name: str) -> int:
    v = os.getenv(name, "").strip()
    return int(v) if v.lstrip("-").isdigit() else 0


ADMIN_ID = _int("ADMIN_ID")
LINK_CHAT_ID = _int("LINK_CHAT_ID")
OR_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
GROQ_KEY = os.getenv("GROQ_API_KEY", "").strip()
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "").strip()
_split = lambda s: [x.strip() for x in s.split(",") if x.strip()]
OR_TEXT = _split(os.getenv("OR_TEXT_MODELS", "meta-llama/llama-3.3-70b-instruct:free"))
OR_VISION = _split(os.getenv("OR_VISION_MODELS", "google/gemma-3-27b-it:free"))
GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
DB_PATH = os.getenv("DB_PATH", "data/irbis.db")
TMP_DIR = os.getenv("TMP_DIR", "tmp")
SHOTS_DIR = "data/shots"
SESSION_FILE = "data/tiktok_state.json"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

log = logging.getLogger("irbis")
esc = html.escape

CATS = ["Pitbike", "Enduro", "Motocross", "Мотообзоры", "Ремонт и обслуживание",
        "Сравнения мотоциклов", "Мотоистории", "Мотоэксплуатация",
        "AI-видео о мотоциклах", "Развлекательный мото-контент"]
PRESETS = {
    "pit": ("Pitbike", "pitbike питбайк"),
    "end": ("Эндуро", "эндуро мотоцикл"),
    "crs": ("Мотокросс", "мотокросс"),
    "rev": ("Мотообзоры", "обзор мотоцикла"),
    "rep": ("Ремонт", "ремонт мотоцикла"),
    "cmp": ("Сравнения", "сравнение мотоциклов"),
    "sto": ("Мотоистории", "мотоистория"),
    "fun": ("Развлекательное", "мото приколы"),
}
# В Edge TTS подтверждены два актуальных русских Neural-голоса. Десять профилей —
# это разные спокойные настройки тембра/темпа на их основе, а не выдуманные личности.
VOICE_PROFILES = [
    {"id":"calm_m1","name":"Атмосферный","voice":"ru-RU-DmitryNeural","rate":"-8%","pitch":"-2Hz","gender":"Мужской","desc":"Низкий, ровный, кинематографичный"},
    {"id":"calm_m2","name":"Бархатный","voice":"ru-RU-DmitryNeural","rate":"-12%","pitch":"-4Hz","gender":"Мужской","desc":"Глубокий и мягкий"},
    {"id":"calm_m3","name":"Документальный","voice":"ru-RU-DmitryNeural","rate":"-3%","pitch":"-1Hz","gender":"Мужской","desc":"Чёткий, спокойный рассказчик"},
    {"id":"calm_m4","name":"Мягкий бас","voice":"ru-RU-DmitryNeural","rate":"-6%","pitch":"-6Hz","gender":"Мужской","desc":"Более низкая подача"},
    {"id":"calm_m5","name":"Нейтральный","voice":"ru-RU-DmitryNeural","rate":"+0%","pitch":"+0Hz","gender":"Мужской","desc":"Естественная повседневная речь"},
    {"id":"calm_f1","name":"Нежный","voice":"ru-RU-SvetlanaNeural","rate":"-8%","pitch":"-1Hz","gender":"Женский","desc":"Мягкий и ненавязчивый"},
    {"id":"calm_f2","name":"Воздушный","voice":"ru-RU-SvetlanaNeural","rate":"-4%","pitch":"+2Hz","gender":"Женский","desc":"Лёгкая, чистая подача"},
    {"id":"calm_f3","name":"История","voice":"ru-RU-SvetlanaNeural","rate":"-11%","pitch":"-2Hz","gender":"Женский","desc":"Медленный сторителлинг"},
    {"id":"calm_f4","name":"Дикторский","voice":"ru-RU-SvetlanaNeural","rate":"-2%","pitch":"+0Hz","gender":"Женский","desc":"Спокойный профессиональный тон"},
    {"id":"calm_f5","name":"Тёплый","voice":"ru-RU-SvetlanaNeural","rate":"-6%","pitch":"+1Hz","gender":"Женский","desc":"Тёплая расслабленная интонация"},
]
VOICES = [x["voice"] for x in VOICE_PROFILES]

def voice_profile(profile_id):
    return next((x for x in VOICE_PROFILES if x["id"] == profile_id), VOICE_PROFILES[0])


def setup_logging() -> None:
    os.makedirs("data", exist_ok=True)
    fmt = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for h in (logging.StreamHandler(),
              RotatingFileHandler("data/bot.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")):
        h.setFormatter(fmt)
        root.addHandler(h)


# ───────────────────────── БАЗА ДАННЫХ ─────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS videos(
  id INTEGER PRIMARY KEY AUTOINCREMENT, tiktok_id TEXT UNIQUE NOT NULL, url TEXT,
  author TEXT, description TEXT, published_at TEXT, plays INTEGER, likes INTEGER,
  category TEXT, topic TEXT, analysis TEXT, mode TEXT, query TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS trends(
  id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT UNIQUE NOT NULL, summary TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  job_id INTEGER PRIMARY KEY, file_id TEXT, caption TEXT, status TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS publications(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER, caption TEXT, status TEXT, note TEXT,
  created_at TEXT DEFAULT CURRENT_TIMESTAMP);
"""


class Database:
    def __init__(self, path: str):
        self.path, self.conn = path, None

    async def init(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        self.conn = await aiosqlite.connect(self.path)
        await self.conn.execute("PRAGMA journal_mode=WAL")
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self):
        if self.conn:
            await self.conn.close()

    async def run(self, sql, args=()):
        cur = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cur.rowcount

    async def fetch(self, sql, args=()):
        async with self.conn.execute(sql, args) as c:
            return await c.fetchall()

    async def get(self, key, default=""):
        r = await self.fetch("SELECT value FROM settings WHERE key=?", (key,))
        return r[0][0] if r else default

    async def put(self, key, value):
        await self.run("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (key, str(value)))

    async def has_video(self, tid):
        return bool(await self.fetch("SELECT 1 FROM videos WHERE tiktok_id=?", (tid,)))

    async def backup(self) -> str:
        os.makedirs("data/backups", exist_ok=True)
        await self.conn.commit()
        dst = f"data/backups/irbis_{time.strftime('%Y%m%d_%H%M%S')}.db"
        shutil.copy2(self.path, dst)
        for old in sorted(os.listdir("data/backups"))[:-7]:
            os.remove(os.path.join("data/backups", old))
        return dst


DB = Database(DB_PATH)
BOT: Bot = None  # type: ignore
TASKS: set = set()


def spawn(coro, name: str, timeout: int = 1800):
    async def guard():
        try:
            await asyncio.wait_for(coro, timeout)
        except asyncio.TimeoutError:
            log.error("task timeout: %s", name)
        except Exception:
            log.exception("task failed: %s", name)
    t = asyncio.create_task(guard())
    TASKS.add(t)
    t.add_done_callback(TASKS.discard)


def kb(rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in r] for r in rows])


BACK = [("◀️ Меню", "m:home")]


class Progress:
    def __init__(self, chat_id, msg_id):
        self.chat_id, self.msg_id, self.last = chat_id, msg_id, 0.0

    async def set(self, text, markup=None, force=False):
        if not force and time.time() - self.last < 2:
            return
        self.last = time.time()
        with contextlib.suppress(Exception):
            await BOT.edit_message_text(text, chat_id=self.chat_id, message_id=self.msg_id, reply_markup=markup)


# ───────────────────────── ИИ (с резервными сервисами) ─────────────────────────
class AIError(Exception):
    pass


_ai_lock = asyncio.Lock()
_ai_last = 0.0


async def _post(session, url, headers, payload, timeout=70):
    async with session.post(url, headers=headers, json=payload, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
        txt = await r.text()
        if r.status != 200:
            raise AIError(f"HTTP {r.status}: {txt[:160]}")
        return json.loads(txt)


async def ai_ask(prompt: str, system: str = "", images=None, max_tokens: int = 900) -> str:
    """Перебирает OpenRouter → Groq → Gemini. Каждый вариант пробуется один раз, без бесконечных повторов."""
    global _ai_last
    images = images or []
    errors = []
    async with _ai_lock:  # по одному запросу, с паузой — защита от лимитов
        wait = 2.0 - (time.time() - _ai_last)
        if wait > 0:
            await asyncio.sleep(wait)
        async with aiohttp.ClientSession() as s:
            if OR_KEY:
                for model in (OR_VISION if images else OR_TEXT):
                    try:
                        content = [{"type": "text", "text": prompt}] + [
                            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + __import__("base64").b64encode(i).decode()}}
                            for i in images]
                        msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": content if images else prompt}]
                        d = await _post(s, "https://openrouter.ai/api/v1/chat/completions",
                                        {"Authorization": f"Bearer {OR_KEY}"},
                                        {"model": model, "messages": msgs, "max_tokens": max_tokens})
                        out = d["choices"][0]["message"]["content"]
                        if out:
                            _ai_last = time.time()
                            return out
                        raise AIError("пустой ответ")
                    except Exception as e:
                        errors.append(f"OR {model}: {e}")
            if GROQ_KEY and not images:
                try:
                    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
                    d = await _post(s, "https://api.groq.com/openai/v1/chat/completions",
                                    {"Authorization": f"Bearer {GROQ_KEY}"},
                                    {"model": GROQ_MODEL, "messages": msgs, "max_tokens": max_tokens})
                    _ai_last = time.time()
                    return d["choices"][0]["message"]["content"]
                except Exception as e:
                    errors.append(f"Groq: {e}")
            if GEMINI_KEY:
                try:
                    parts = [{"text": (system + "\n\n" if system else "") + prompt}] + [
                        {"inline_data": {"mime_type": "image/jpeg", "data": __import__("base64").b64encode(i).decode()}} for i in images]
                    d = await _post(s, f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_KEY}",
                                    {}, {"contents": [{"parts": parts}], "generationConfig": {"maxOutputTokens": max_tokens}})
                    _ai_last = time.time()
                    return d["candidates"][0]["content"]["parts"][0]["text"]
                except Exception as e:
                    errors.append(f"Gemini: {e}")
    _ai_last = time.time()
    log.warning("AI failed: %s", " | ".join(errors))
    raise AIError("все ИИ-сервисы недоступны: " + "; ".join(errors)[:300])


def parse_json(text: str) -> dict:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise AIError("в ответе ИИ нет JSON")
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError as e:
        raise AIError(f"битый JSON: {e}")


ANALYST_SYS = ("Ты — ИИ-аналитик трендов TikTok. Твоя специализация — ТОЛЬКО мотоциклетная тематика. "
               "Ролики на другие темы помечай is_moto=false. Отвечай строго JSON на русском, без пояснений.")


def analyst_prompt(meta: dict, with_frames: bool) -> str:
    return (f"Проанализируй TikTok-видео. Автор: {meta['author']}. Описание: {meta['desc'][:400]}. "
            f"Просмотры: {meta['plays']}, лайки: {meta['likes']}, дата: {meta['created']}. "
            f"{'К сообщению приложены ключевые кадры ролика. ' if with_frames else 'Кадров нет, опирайся на описание. '}"
            f"Допустимые категории: {', '.join(CATS)}. Ответь ТОЛЬКО JSON вида: "
            '{"is_moto": true|false, "category": "...", "topic": "...", "why_views": "почему может набирать просмотры", '
            '"script": "как построен сценарий", "presentation": "подача", "effects": "эффекты", '
            '"editing": "монтаж и переходы", "retention": "что удерживает внимание"}')


# ───────────────────────── БРАУЗЕР / TIKTOK ─────────────────────────
class TikTokBlocked(Exception):
    pass


class TikTokError(Exception):
    pass


BROWSER_LOCK = asyncio.Lock()  # один Chromium за раз на контейнер
VIDEO_RE = re.compile(r"/video/(\d+)")
CHROMIUM_ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu", "--disable-extensions",
                 "--mute-audio", "--disable-background-networking"]


def ensure_chromium():
    """Скачивает Chromium при первом запуске, если его нет."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            if os.path.exists(p.chromium.executable_path):
                return
    except Exception as e:
        log.warning("проверка chromium: %s", e)
    log.info("устанавливаю chromium…")
    subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=False)


@contextlib.asynccontextmanager
async def chromium(storage_state=None):
    from playwright.async_api import async_playwright
    async with BROWSER_LOCK:
        pw = browser = ctx = None
        try:
            pw = await async_playwright().start()
            browser = await pw.chromium.launch(headless=True, args=CHROMIUM_ARGS)
            ctx = await browser.new_context(viewport={"width": 1280, "height": 800}, locale="ru-RU",
                                            user_agent=UA, storage_state=storage_state)
            ctx.set_default_timeout(30000)
            yield ctx
        except MemoryError:
            raise TikTokError("не хватает оперативной памяти для Chromium")
        finally:
            for obj, fn in ((ctx, "close"), (browser, "close"), (pw, "stop")):
                if obj:
                    with contextlib.suppress(Exception):
                        await getattr(obj, fn)()


async def _captcha(page):
    n = await page.locator('#captcha-verify-container-main-page, .captcha-verify-container, [class*="captcha_verify"], [id*="captcha"]').count()
    if n:
        raise TikTokBlocked("TikTok показывает капчу / ограничивает автоматический доступ")


async def tt_search(ctx, query: str, limit: int):
    page = await ctx.new_page()
    try:
        await page.goto(f"https://www.tiktok.com/search/video?q={quote(query)}", wait_until="domcontentloaded", timeout=45000)
        await page.wait_for_timeout(2500)
        await _captcha(page)
        try:
            await page.wait_for_selector('a[href*="/video/"]', timeout=25000)
        except Exception:
            await _captcha(page)
            raise TikTokError("результаты поиска не загрузились")
        links = {}
        for _ in range(8):
            hrefs = await page.eval_on_selector_all('a[href*="/video/"]', "els => els.map(e => e.href)")
            for h in hrefs:
                m = VIDEO_RE.search(h)
                if m:
                    links.setdefault(m.group(1), h.split("?")[0])
            if len(links) >= limit:
                break
            await page.mouse.wheel(0, 2500)
            await page.wait_for_timeout(1500)
        return list(links.items())[:limit]
    finally:
        with contextlib.suppress(Exception):
            await page.close()


def parse_meta(raw) -> dict:
    out = {"desc": "", "author": "", "created": "", "plays": 0, "likes": 0, "cover": ""}
    try:
        d = json.loads(raw)["__DEFAULT_SCOPE__"]["webapp.video-detail"]["itemInfo"]["itemStruct"]
        out["desc"] = d.get("desc", "")
        out["author"] = (d.get("author") or {}).get("uniqueId", "")
        st = d.get("stats") or {}
        out["plays"], out["likes"] = int(st.get("playCount", 0)), int(st.get("diggCount", 0))
        out["cover"] = (d.get("video") or {}).get("cover", "")
        if d.get("createTime"):
            out["created"] = datetime.utcfromtimestamp(int(d["createTime"])).strftime("%Y-%m-%d")
    except Exception:
        pass
    return out


async def tt_capture(ctx, url: str, vid: str) -> dict:
    page = await ctx.new_page()
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await _captcha(page)
        raw = await page.evaluate("() => { const s=document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__'); return s ? s.textContent : null }")
        meta = parse_meta(raw)
        if not meta["desc"]:
            meta["desc"] = await page.title()
        frames = []
        try:
            await page.wait_for_selector("video", timeout=10000)
            await page.evaluate("() => { const v=document.querySelector('video'); if(v){v.muted=true; v.play().catch(()=>{});} }")
            await page.wait_for_timeout(1500)
            t = await page.evaluate("() => { const v=document.querySelector('video'); return v ? v.currentTime : 0 }")
            if t and t > 0.1:  # видео реально играет (в Chromium может не быть H.264)
                el = page.locator("video").first
                for _ in range(3):
                    frames.append(await el.screenshot(type="jpeg", quality=60))
                    await page.wait_for_timeout(2500)
        except Exception:
            pass
        if meta["cover"]:
            with contextlib.suppress(Exception):
                async with aiohttp.ClientSession() as s, s.get(meta["cover"], timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status == 200:
                        frames.append(await r.read())
        if not frames:
            frames.append(await page.screenshot(type="jpeg", quality=55))
        return {"id": vid, "url": url, "meta": meta, "frames": frames[:4]}
    finally:
        with contextlib.suppress(Exception):
            await page.close()


def save_shots(vid: str, frames):
    os.makedirs(SHOTS_DIR, exist_ok=True)
    for i, f in enumerate(frames):
        with open(f"{SHOTS_DIR}/{vid}_{i}.jpg", "wb") as fh:
            fh.write(f)
    files = sorted((os.path.join(SHOTS_DIR, x) for x in os.listdir(SHOTS_DIR)), key=os.path.getmtime)
    for old in files[:-400]:
        with contextlib.suppress(OSError):
            os.remove(old)


# ───────────────────────── ЦИКЛ ПОИСКА ТРЕНДОВ ─────────────────────────
RUNNING = {"cycle": False}


async def trend_cycle(chat_id: int, msg_id: int, query: str, limit: int = 25):
    prog = Progress(chat_id, msg_id)
    st = dict(found=0, new=0, moto=0, excluded=0, failed=0, noai=0)
    captured, err, notes = [], None, []
    back = kb([BACK])
    try:
        # Фаза 1: браузер. Максимум 3 попытки поиска; капчу повторно не долбим.
        for attempt in range(1, 4):
            try:
                await prog.set(f"🔎 Поиск «{esc(query)}»… попытка {attempt}/3", force=True)
                async with chromium() as ctx:
                    items = await tt_search(ctx, query, limit)
                    st["found"] = len(items)
                    fresh = [(i, u) for i, u in items if not await DB.has_video(i)]
                    for n, (vid, url) in enumerate(fresh, 1):
                        await prog.set(f"🎞 Сбор кадров {n}/{len(fresh)}\nНайдено: {len(items)}, новых: {len(fresh)}")
                        try:
                            captured.append(await asyncio.wait_for(tt_capture(ctx, url, vid), 60))
                        except TikTokBlocked:
                            raise
                        except Exception as e:
                            st["failed"] += 1
                            log.warning("capture %s: %s", vid, e)
                err = None
                break
            except TikTokBlocked as e:
                err = e
                break
            except Exception as e:
                err = e
                log.warning("попытка %s: %s", attempt, e)
                if captured:
                    break
                await asyncio.sleep(5 * attempt)
        if err and not captured:
            await prog.set(f"❌ Не удалось получить видео TikTok:\n{esc(str(err))[:300]}\n\nРезультаты не создавались.", back, force=True)
            return
        if err:
            notes.append(f"⚠️ Сбор прерван: {esc(str(err))[:120]}")
        st["new"] = len(captured)
        if not captured:
            await prog.set(f"ℹ️ Найдено {st['found']}, новых видео нет (все уже в базе).", back, force=True)
            return

        # Фаза 2: ИИ-анализ (браузер уже закрыт — RAM свободна)
        analyses = []
        for n, cap in enumerate(captured, 1):
            await prog.set(f"🧠 Анализ ИИ {n}/{len(captured)}")
            meta, mode, res = cap["meta"], "vision", None
            try:
                res = parse_json(await ai_ask(analyst_prompt(meta, True), ANALYST_SYS, cap["frames"]))
            except AIError as e1:
                log.warning("vision-анализ %s: %s", cap["id"], e1)
                try:
                    mode = "text"
                    res = parse_json(await ai_ask(analyst_prompt(meta, False), ANALYST_SYS))
                except AIError as e2:
                    log.warning("text-анализ %s: %s", cap["id"], e2)
            if res is None:  # ИИ недоступен — не выдумываем результат
                st["noai"] += 1
                continue  # не сохраняем: повторим при следующем цикле
            is_moto = bool(res.get("is_moto"))
            cat = str(res.get("category", ""))
            cat = next((c for c in CATS if c.lower() == cat.lower()), cat) if is_moto else "excluded"
            if is_moto:
                st["moto"] += 1
                save_shots(cap["id"], cap["frames"])
                analyses.append(res)
            else:
                st["excluded"] += 1
            await DB.run("INSERT OR IGNORE INTO videos(tiktok_id,url,author,description,published_at,plays,likes,category,topic,analysis,mode,query) "
                         "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (cap["id"], cap["url"], meta["author"], meta["desc"][:500], meta["created"], meta["plays"], meta["likes"],
                          cat, str(res.get("topic", ""))[:200], json.dumps(res, ensure_ascii=False), mode, query))

        # Тренды (первый ИИ делает вывод по пачке)
        if len(analyses) >= 3:
            try:
                await prog.set("📈 Формирую тренды…", force=True)
                brief = "\n".join(f"- {a.get('topic')}: {a.get('why_views')}; {a.get('script')}" for a in analyses[:15])
                t = parse_json(await ai_ask("По анализу мото-роликов выдели 3 актуальных тренда/формата. Ответь JSON: "
                                            '{"trends":[{"title":"...","summary":"..."}]}\n' + brief, ANALYST_SYS))
                for tr in t.get("trends", [])[:3]:
                    await DB.run("INSERT OR IGNORE INTO trends(title,summary) VALUES(?,?)",
                                 (str(tr.get("title", ""))[:120], str(tr.get("summary", ""))[:600]))
            except AIError:
                notes.append("⚠️ Сводку трендов собрать не удалось (ИИ недоступен).")
        if st["noai"]:
            notes.append(f"⚠️ {st['noai']} видео без анализа: ИИ недоступен, они не сохранены и будут обработаны в следующий раз.")
        await prog.set(f"✅ <b>Цикл завершён</b> — «{esc(query)}»\n\nНайдено: {st['found']}\nНовых: {st['new']}\n"
                       f"Мото-тематика: {st['moto']}\nОтсеяно как не мото: {st['excluded']}\nОшибок сбора: {st['failed']}"
                       + ("\n\n" + "\n".join(notes) if notes else ""), kb([[("🗂 База видео", "m:videodb"), ("📊 Аналитика", "m:analytics")], BACK]), force=True)
    except Exception as e:
        log.exception("trend_cycle")
        await prog.set(f"❌ Ошибка цикла: {esc(str(e))[:300]}", back, force=True)
    finally:
        RUNNING["cycle"] = False


# ───────────────────────── ОЗВУЧКА (бесплатно, Edge-TTS) ─────────────────────────
async def voice_settings():
    v = await DB.get("voice", VOICES[0])
    return (v if v in VOICES else VOICES[0]), int(await DB.get("rate", "0")), int(await DB.get("volume", "0"))


async def synth(text: str, path: str):
    profile = voice_profile(await DB.get("voice_profile", "calm_m1"))
    _, rate_adjust, vol = await voice_settings()
    base_rate = int(profile["rate"].replace("%", ""))
    final_rate = max(-50, min(50, base_rate + rate_adjust))
    await edge_tts.Communicate(text, profile["voice"], rate=f"{final_rate:+d}%",
                               volume=f"{vol:+d}%", pitch=profile["pitch"]).save(path)



# ───────────────────────── IRBIS VIDEO ENGINE ─────────────────────────
VW, VH, VFPS = 720, 1280, 20
PALETTES = [
    ((8,13,27),(22,34,57),(0,220,190),(255,190,65),(245,248,255)),
    ((18,12,27),(43,27,52),(255,91,125),(255,204,102),(255,246,239)),
    ((9,20,22),(20,43,42),(135,220,125),(244,205,105),(240,250,239)),
    ((13,17,35),(30,39,73),(105,160,255),(190,140,255),(245,247,255)),
    ((26,17,12),(55,37,25),(255,151,70),(255,218,145),(255,245,226)),
]
def _vf(size, bold=False):
    paths = (["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"] if bold else
             ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"])
    for p in paths:
        if os.path.exists(p):
            try: return ImageFont.truetype(p, size)
            except Exception: pass
    return ImageFont.load_default()

def _vwrap(draw, text, font, width):
    out, line = [], ""
    for word in str(text).split():
        test = (line + " " + word).strip()
        if draw.textbbox((0,0), test, font=font)[2] <= width or not line: line = test
        else: out.append(line); line = word
    if line: out.append(line)
    return out

def _vround(d, box, fill, outline=None, radius=24, width=2):
    d.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def _vbike_art(d, cx, cy, scale, ac, ac2, fg, variant="pitbike", progress=0.0):
    """Detailed original vector illustration of a dirt bike; all geometry is drawn locally."""
    def P(x,y): return (int(cx+x*scale),int(cy+y*scale))
    def line(points, fill, width=7):
        d.line([P(x,y) for x,y in points], fill=fill, width=max(2,int(width*scale)), joint="curve")
    def circle(x,y,r,outline,fill=None,w=7):
        X,Y=P(x,y); rr=int(r*scale)
        d.ellipse((X-rr,Y-rr,X+rr,Y+rr),outline=outline,fill=fill,width=max(2,int(w*scale)))
    # wheels, spokes and knobby tires
    for wx in (-125,125):
        circle(wx,75,67,fg,None,11); circle(wx,75,53,ac2,None,4); circle(wx,75,9,ac2,ac2,2)
        for a in range(0,360,45):
            rad=math.radians(a)
            line([(wx+10*math.cos(rad),75+10*math.sin(rad)),(wx+49*math.cos(rad),75+49*math.sin(rad))],fg,2)
        for a in range(0,360,30):
            rad=math.radians(a)
            x1,y1=P(wx+68*math.cos(rad),75+68*math.sin(rad))
            x2,y2=P(wx+77*math.cos(rad),75+77*math.sin(rad))
            d.line((x1,y1,x2,y2),fill=fg,width=max(2,int(4*scale)))
    # chassis, swingarm and fork
    line([(-125,75),(-35,-5),(65,5),(125,75)],ac,13)
    line([(-35,-5),(10,70),(125,75)],ac2,9)
    line([(65,5),(112,-55),(125,75)],fg,9)
    line([(-125,75),(-80,-48),(-20,-48)],ac2,12)
    # engine and exhaust
    circle(5,34,38,fg,(35,48,62),6)
    line([(-15,8),(20,8),(38,45),(8,65),(-18,48),(-15,8)],ac2,5)
    line([(15,-4),(58,-24),(94,-20),(110,-5)],fg,6)
    # seat, tank, fenders, bars
    d.polygon([P(-66,-58),P(4,-63),P(45,-38),P(7,-22),P(-54,-30)],fill=ac)
    d.polygon([P(-48,-65),P(8,-94),P(70,-68),P(36,-44),P(-24,-47)],fill=ac2)
    d.polygon([P(68,-62),P(145,-43),P(166,-28),P(88,-39)],fill=fg)
    d.polygon([P(-85,-52),P(-157,-27),P(-179,-12),P(-112,-28)],fill=fg)
    line([(85,-62),(115,-103),(158,-108)],fg,7)
    line([(135,-107),(168,-107)],ac2,7)
    # fork guards and brake disc
    line([(103,-37),(125,60)],ac2,12)
    circle(-125,75,28,ac2,None,3)
    # subtle moving dust trail
    for j in range(12):
        x=-210-j*13+int(progress*18)
        y=105+(j*17)%65
        r=max(2,int((12-j*.6)*scale))
        d.ellipse((int(cx+x*scale-r),int(cy+y*scale-r),int(cx+x*scale+r),int(cy+y*scale+r)),
                  fill=(90,112,130))

def _vtechnical_art(d, kind, palette, progress, idx):
    bg,panel,ac,ac2,fg=palette
    if kind in ("bike","motorcycle","vehicle","pitbike"):
        _vbike_art(d,360,650,1.35,ac,ac2,fg,progress=progress)
    elif kind in ("engine","motor","motorcycle_engine"):
        # Cutaway-style engine block with piston, crankshaft, gears and callouts.
        _vround(d,(190,475,530,770),(25,39,55),ac,34,5)
        d.polygon([(230,510),(465,510),(500,585),(475,720),(250,720),(215,610)],fill=(53,68,82),outline=fg)
        d.rectangle((295,495,425,625),fill=(83,101,117),outline=ac2,width=5)
        d.rectangle((315,525,405,580),fill=ac2)
        d.line((360,580,360,675),fill=fg,width=16)
        d.ellipse((300,640,420,760),outline=ac,width=13)
        d.ellipse((340,680,380,720),fill=ac2)
        for x,y,label in [(240,520,"ЦИЛИНДР"),(470,555,"ПОРШЕНЬ"),(450,735,"КОЛЕНВАЛ")]:
            d.line((x,y,x+(-40 if x>360 else 35),y+(-35 if y>650 else 35)),fill=ac2,width=4)
            d.ellipse((x-5,y-5,x+5,y+5),fill=ac2)
    elif kind in ("helmet","gear","safety"):
        d.arc((180,455,545,810),180,360,fill=fg,width=22)
        d.pieslice((180,455,545,810),180,355,fill=ac,outline=ac2,width=8)
        d.polygon([(360,630),(530,650),(485,690),(370,675)],fill=ac2)
        d.arc((230,520,500,760),195,340,fill=fg,width=9)
        d.line((270,720,450,720),fill=fg,width=8)
    elif kind in ("tire","wheel","tyre"):
        d.ellipse((210,470,510,770),outline=fg,width=30)
        d.ellipse((255,515,465,725),outline=ac,width=12)
        d.ellipse((325,585,395,655),fill=ac2)
        for a in range(0,360,20):
            r=math.radians(a)
            x1=360+145*math.cos(r); y1=620+145*math.sin(r)
            x2=360+175*math.cos(r); y2=620+175*math.sin(r)
            d.line((int(x1),int(y1),int(x2),int(y2)),fill=fg,width=7)
    elif kind in ("suspension","fork"):
        d.line((280,480,430,760),fill=fg,width=27)
        d.line((320,470,470,750),fill=ac2,width=12)
        for j in range(8):
            y=520+j*24
            d.line((300+j*0.5,y,380+j*0.5,y+18),fill=ac,width=7)
        d.ellipse((245,455,335,545),outline=ac,width=8)
        d.ellipse((400,700,490,790),outline=ac,width=8)
    elif kind in ("rider","riding","motocross"):
        # Rider silhouette leaning forward above a minimal dirt-bike chassis.
        _vbike_art(d,360,735,.92,ac,ac2,fg,progress=progress)
        d.ellipse((315,420,405,510),fill=ac2,outline=fg,width=6)
        d.polygon([(325,500),(405,500),(455,610),(385,650),(300,585)],fill=ac)
        d.line((330,545,260,620,245,675),fill=fg,width=22)
        d.line((410,555,475,610,500,645),fill=fg,width=22)
        d.line((350,610,300,700,265,730),fill=ac2,width=22)
        d.line((410,610,455,690,490,710),fill=ac2,width=22)
    elif kind in ("track","terrain","offroad"):
        d.polygon([(48,760),(150,650),(230,710),(350,520),(450,680),(560,570),(672,720),(672,880),(48,880)],fill=(35,55,61))
        d.line((48,760,150,650,230,710,350,520,450,680,560,570,672,720),fill=ac,width=10)
        for j in range(9):
            x=70+j*72; y=820-(j*37)%140
            d.ellipse((x,y,x+5,y+5),fill=ac2)
    else:
        _vbike_art(d,360,650,1.2,ac,ac2,fg,progress=progress)


# Wikimedia Commons photo layer. Only openly licensed files with visible attribution are used.
_VPHOTO_KINDS = {
    "bike": "dirt bike motorcycle motocross",
    "motorcycle": "dirt bike motorcycle motocross",
    "vehicle": "dirt bike motorcycle motocross",
    "pitbike": "pit bike dirt bike motorcycle",
    "engine": "motorcycle dirt bike engine close up",
    "motor": "motorcycle dirt bike engine close up",
    "motorcycle_engine": "motorcycle dirt bike engine close up",
    "helmet": "motocross off road motorcycle helmet",
    "gear": "motocross protective gear motorcycle",
    "safety": "motocross protective gear helmet",
    "tire": "dirt bike motocross tire wheel",
    "wheel": "dirt bike motocross tire wheel",
    "tyre": "dirt bike motocross tire wheel",
    "suspension": "motocross dirt bike front suspension fork",
    "fork": "motocross dirt bike front suspension fork",
    "rider": "motocross rider dirt bike action",
    "riding": "motocross rider dirt bike action",
    "motocross": "motocross rider dirt bike action",
    "track": "motocross dirt track race circuit",
    "terrain": "off road motocross dirt track",
    "offroad": "off road motocross dirt track",
}

def _vplain_meta(value, limit=90):
    value = re.sub(r"<[^>]+>", " ", str(value or ""))
    value = html.unescape(re.sub(r"\s+", " ", value)).strip()
    return value[:limit]

async def _vcommons_asset(session, query):
    """Search Commons, download a moderate thumbnail and return license/author credit."""
    query = re.sub(r"[^\w\s-]", " ", str(query or ""), flags=re.UNICODE)
    query = re.sub(r"\s+", " ", query).strip()[:110]
    if len(query) < 4:
        return None
    cache_dir = os.path.join("data", "visual_assets")
    os.makedirs(cache_dir, exist_ok=True)
    key = hashlib.sha256(query.lower().encode("utf-8")).hexdigest()[:20]
    image_path = os.path.join(cache_dir, key + ".jpg")
    meta_path = os.path.join(cache_dir, key + ".json")
    if os.path.exists(image_path) and os.path.getsize(image_path) > 12000:
        try:
            with open(meta_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            with Image.open(image_path) as check:
                check.verify()
            return {"path": image_path, **meta}
        except Exception:
            with contextlib.suppress(OSError): os.remove(image_path)

    params = {
        "action": "query", "generator": "search", "gsrsearch": "filetype:bitmap " + query,
        "gsrnamespace": "6", "gsrlimit": "10", "prop": "imageinfo",
        "iiprop": "url|size|mime|extmetadata", "iiurlwidth": "1100",
        "iiextmetadatafilter": "LicenseShortName|Artist|Credit|LicenseUrl|UsageTerms",
        "format": "json", "formatversion": "2",
    }
    headers = {"User-Agent": "DANIL-IRBIS-VideoBot/1.0 (Wikimedia Commons media attribution)"}
    try:
        async with session.get("https://commons.wikimedia.org/w/api.php", params=params, headers=headers) as resp:
            if resp.status != 200: return None
            payload = await resp.json(content_type=None)
        pages = payload.get("query", {}).get("pages", [])
        if isinstance(pages, dict): pages = list(pages.values())
        candidates = []
        for page in pages:
            infos = page.get("imageinfo") or []
            if not infos: continue
            info = infos[0]
            mime = str(info.get("mime", "")).lower()
            width, height = int(info.get("width") or 0), int(info.get("height") or 0)
            if mime not in ("image/jpeg", "image/png", "image/webp") or min(width, height) < 420:
                continue
            if max(width, height) > 30000 or int(info.get("size") or 0) > 30000000:
                continue
            ext = info.get("extmetadata") or {}
            license_name = _vplain_meta((ext.get("LicenseShortName") or {}).get("value"), 60)
            license_url = _vplain_meta((ext.get("LicenseUrl") or {}).get("value"), 180)
            # Commons requires free licensing; keep only results carrying a recognizable license.
            license_low = license_name.lower()
            allowed = any(x in license_low for x in (
                "cc", "creative commons", "public domain", "gfdl", "gnu", "free art", "fal"))
            if not allowed: continue
            artist = _vplain_meta((ext.get("Artist") or {}).get("value") or
                                  (ext.get("Credit") or {}).get("value") or "Автор не указан", 70)
            title = str(page.get("title") or "Изображение Commons")
            page_url = "https://commons.wikimedia.org/wiki/" + quote(title.replace(" ", "_"), safe="():,._-")
            thumb = info.get("thumburl") or info.get("url")
            if thumb: candidates.append((info, title, page_url, license_name, license_url, artist, thumb))
        if not candidates: return None
        # First search result with valid dimensions and open license is usually the most relevant.
        for info, title, page_url, license_name, license_url, artist, thumb in candidates[:6]:
            try:
                async with session.get(thumb, headers=headers) as resp:
                    if resp.status != 200: continue
                    raw = await resp.content.read(5_000_001)
                if len(raw) < 12000 or len(raw) > 5_000_000: continue
                import io
                with Image.open(io.BytesIO(raw)) as im:
                    im.load()
                    if im.width < 420 or im.height < 300: continue
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    im.thumbnail((1400, 1100), Image.Resampling.LANCZOS)
                    im.save(image_path, "JPEG", quality=88, optimize=True)
                meta = {"credit": artist, "license": license_name or "Free license",
                        "license_url": license_url, "page_url": page_url,
                        "title": title.replace("File:", "")[:100]}
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump(meta, f, ensure_ascii=False)
                return {"path": image_path, **meta}
            except Exception:
                continue
    except Exception as e:
        log.info("Commons visual search skipped: %s", str(e)[:180])
    return None

async def _vprepare_assets(data):
    """Preload a few distinct real photos; a missing/blocked source never stops video rendering."""
    scenes = data.get("scenes") or []
    chosen = []
    seen = set()
    for scene in scenes:
        kind = str(scene.get("visual_type", "diagram")).lower()
        # Preserve purpose-built vector charts/timelines; fetch photos only for photo-like scenes
        # or storytelling backgrounds. The AI can explicitly choose visual_type="photo".
        if kind not in _VPHOTO_KINDS and kind != "photo" and data.get("style") != "story":
            continue
        query = str(scene.get("visual_query") or _VPHOTO_KINDS.get(kind, ""))
        if not query: continue
        signature = re.sub(r"\W+", " ", query.lower()).strip()
        if signature in seen: continue
        seen.add(signature)
        chosen.append((scene, query))
        if len(chosen) >= 5: break
    if not chosen: return 0
    timeout = aiohttp.ClientTimeout(total=24, connect=8, sock_read=15)
    connector = aiohttp.TCPConnector(limit=3, ttl_dns_cache=300)
    found = 0
    try:
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            results = await asyncio.gather(*(_vcommons_asset(session, q) for _, q in chosen), return_exceptions=True)
        for (scene, query), result in zip(chosen, results):
            if isinstance(result, dict) and result.get("path"):
                scene["asset"] = result
                found += 1
    except Exception as e:
        log.info("Visual asset preparation failed safely: %s", str(e)[:180])
    return found

def _vdraw_story_background(im, scene):
    asset = scene.get("_asset_image")
    if asset is None:
        return False
    # Image was resized and graded once before the frame loop to keep memory/CPU use low.
    im.paste(asset, (0, 0))
    return True

def _vdraw_story_photo_overlay(d, scene, palette, progress):
    bg, panel, ac, ac2, fg = palette
    label = str(scene.get("visual_label") or "ИСТОРИЯ")[:32].upper()
    _vround(d, (48, 810, 672, 890), (8, 13, 22), ac, 22, 2)
    d.text((76, 832), label, font=_vf(28, True), fill=fg)
    cx, cy = 360 + int(math.sin(progress * math.tau) * 12), 665
    r = 20 + int(7 * (0.5 + 0.5 * math.sin(progress * math.tau * 2)))
    d.ellipse((cx-r, cy-r, cx+r, cy+r), outline=ac2, width=5)
    d.ellipse((cx-5, cy-5, cx+5, cy+5), fill=ac2)
    credit = scene.get("asset") or {}
    credit_line = f"Фото: {credit.get('title','Commons image')} · {credit.get('credit','автор')} · {credit.get('license','лицензия')}"
    source_line = str(credit.get("page_url") or "https://commons.wikimedia.org/").replace("https://", "")
    d.rounded_rectangle((36, 900, 684, 930), radius=7, fill=(5, 9, 16))
    d.text((48, 902), credit_line[:100], font=_vf(9, True), fill=(240,244,250))
    d.text((48, 916), source_line[:100], font=_vf(8, True), fill=(205,216,230))

def _vdraw_photo(im, d, scene, palette, progress):
    asset = scene.get("_asset_image")
    if asset is None:
        return False
    bg, panel, ac, ac2, fg = palette
    # Photo fills the central visual stage; a subtle tint protects overlaid text contrast.
    # Asset is pre-cropped and toned once by _vrender before rendering frames.
    photo = asset
    mask = Image.new("L", photo.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, 575, 479), radius=26, fill=255)
    im.paste(photo, (72, 380), mask)
    d.rounded_rectangle((72, 380, 648, 860), radius=26, outline=ac, width=4)
    # Animated focus reticle: semantic anchor changes with the selected motorcycle subject.
    kind = str(scene.get("visual_type", "")).lower()
    anchors = {"engine":(.52,.61),"motor":(.52,.61),"motorcycle_engine":(.52,.61),
        "helmet":(.55,.35),"gear":(.55,.42),"safety":(.55,.42),
        "tire":(.27,.72),"wheel":(.27,.72),"tyre":(.27,.72),
        "suspension":(.70,.58),"fork":(.70,.58),"rider":(.52,.40),
        "riding":(.52,.40),"motocross":(.52,.40),"track":(.72,.58),
        "terrain":(.72,.58),"offroad":(.72,.58)}
    ax, ay = anchors.get(kind, (.52,.53))
    cx, cy = 72 + int(ax*576), 380 + int(ay*480)
    pulse = int(5 + 6*(0.5 + 0.5*math.sin(progress*math.tau*2)))
    r = 17 + pulse
    d.ellipse((cx-r,cy-r,cx+r,cy+r), outline=ac2, width=5)
    d.ellipse((cx-5,cy-5,cx+5,cy+5), fill=ac2)
    # Small callout label and source attribution remain visible in the frame.
    label = str(scene.get("visual_label") or "ДЕТАЛЬ")[:28]
    _vround(d, (92, 398, 92+min(410,max(180,18+len(label)*17)), 446), (8,13,22), ac2, 14, 2)
    d.text((108, 409), label.upper(), font=_vf(20, True), fill=fg)
    credit = scene.get("asset") or {}
    credit_line = f"Фото: {credit.get('credit','автор')} · {credit.get('license','лицензия')}"
    source_line = str(credit.get("page_url") or "https://commons.wikimedia.org/").replace("https://", "")
    d.rounded_rectangle((82, 816, 638, 858), radius=8, fill=(5,9,16))
    d.text((94, 819), credit_line[:76], font=_vf(11, True), fill=(240,244,250))
    d.text((94, 836), source_line[:82], font=_vf(9, True), fill=(205,216,230))
    return True

def _vscene(im, scene, title, palette, style, idx, count, progress):
    bg, panel, ac, ac2, fg = palette
    story_has_photo = style == "story" and _vdraw_story_background(im, scene)
    d = ImageDraw.Draw(im)
    d.text((48,42), "DANIL IRBIS  •  AI VIDEO", font=_vf(19,True), fill=ac)
    yy = 102
    for line in _vwrap(d, title[:90], _vf(42,True), 620)[:2]:
        d.text((48,yy), line, font=_vf(42,True), fill=fg); yy += 52

    if style == "story" and not story_has_photo:
        # Vector-illustrated night village, moon, house and moving character (offline fallback).
        d.ellipse((520,170,640,290), fill=(242,222,169))
        for k in range(32):
            x=(k*97+idx*31)%VW; y=110+(k*61+idx*17)%440
            d.ellipse((x,y,x+4,y+4), fill=(180,190,210))
        d.rectangle((0,820,VW,VH), fill=(14,19,28))
        for k in range(5):
            x=k*155-25; h=160+((k+idx)%3)*45
            d.rectangle((x,820-h,x+130,820), fill=(28,35,48), outline=(68,76,91), width=3)
            for wx in range(x+18,x+115,34):
                for wy in range(820-h+30,800,45):
                    d.rectangle((wx,wy,wx+10,wy+15), fill=(195,157,91))
        hx=65+(idx%3)*185
        d.rectangle((hx,610,hx+235,840), fill=(48,38,34), outline=(117,92,70), width=5)
        d.polygon([(hx-20,615),(hx+115,500),(hx+255,615)], fill=(37,31,31))
        d.rectangle((hx+35,680,hx+92,840), fill=(20,24,31), outline=(185,143,91), width=4)
        d.rectangle((hx+130,650,hx+205,720), fill=(225,178,96))
        px=350+int(math.sin(progress*math.pi*2)*28)
        d.ellipse((px-32,680,px+32,744), fill=(14,18,24), outline=ac, width=3)
        d.rounded_rectangle((px-38,740,px+38,870), radius=20, fill=(22,49,48), outline=ac, width=3)
        d.line((px-18,850,px-42,925), fill=(12,15,20), width=15)
        d.line((px+18,850,px+42,925), fill=(12,15,20), width=15)
        _vround(d,(48,390,672,495),(20,25,36),ac,22)
        d.text((75,420), str(scene.get("visual_label","ИСТОРИЯ")).upper()[:32], font=_vf(28,True), fill=ac2)
    elif style == "story":
        _vdraw_story_photo_overlay(d, scene, palette, progress)
    else:
        _vround(d,(48,350,672,865),panel,(75,92,120),30,3)
        kind=str(scene.get("visual_type","diagram")).lower()
        has_photo = _vdraw_photo(im,d,scene,palette,progress)
        if not has_photo and kind in ("bike","motorcycle","vehicle","pitbike","engine","motor","motorcycle_engine",
                    "helmet","gear","safety","tire","wheel","tyre","suspension","fork",
                    "rider","riding","motocross","track","terrain","offroad"):
            _vtechnical_art(d,kind,palette,progress,idx)
        elif not has_photo and kind in ("timer","clock"):
            d.ellipse((220,465,500,745), outline=ac, width=18)
            d.arc((220,465,500,745),-90,-90+int(300*progress),fill=ac2,width=18)
            d.text((360,600),str(scene.get("visual_label","60"))[:8],font=_vf(72,True),fill=fg,anchor="mm")
        elif not has_photo and kind in ("steps","checklist"):
            items=scene.get("visual_items") or ["ПОДГОТОВЬ","ПРОВЕРЬ","ДЕЙСТВУЙ"]
            for j,item in enumerate(items[:5]):
                y=430+j*78
                d.ellipse((95,y,140,y+45),fill=ac)
                d.text((117,y+22),"✓",font=_vf(25,True),fill=bg,anchor="mm")
                d.text((165,y+5),str(item)[:28],font=_vf(25,True),fill=fg)
        elif not has_photo and kind in ("chart","bars"):
            vals=scene.get("visual_values") or [35,65,48,88]
            labels=scene.get("visual_items") or ["A","B","C","D"]
            for j,val in enumerate(vals[:5]):
                x=110+j*115; h=int(220*max(.08,min(1,float(val)/100))*min(1,progress*1.6+.2))
                _vround(d,(x,770-h,x+58,770),ac if j%2==0 else ac2,radius=12)
                d.text((x+29,800),str(labels[j] if j<len(labels) else j+1)[:8],font=_vf(18,True),fill=fg,anchor="mm")
        elif not has_photo and kind in ("comparison","versus"):
            left=(95,420,340,780); right=(380,420,625,780)
            _vround(d,left,(32,48,68),ac,24); _vround(d,right,(32,48,68),ac2,24)
            labels=scene.get("visual_items") or ["ВАРИАНТ А","ВАРИАНТ Б"]
            for j,box in enumerate((left,right)):
                x1,y1,x2,y2=box
                d.text(((x1+x2)//2,y1+42),str(labels[j] if j<len(labels) else f"ВАРИАНТ {j+1}")[:15],
                       font=_vf(20,True),fill=fg,anchor="mm")
                d.ellipse(((x1+x2)//2-38,y1+105,(x1+x2)//2+38,y1+181),outline=ac if j==0 else ac2,width=8)
                d.text(((x1+x2)//2,y1+245),("A" if j==0 else "B"),font=_vf(64,True),fill=fg,anchor="mm")
            d.text((360,600),"VS",font=_vf(32,True),fill=ac2,anchor="mm")
        elif not has_photo and kind in ("timeline","roadmap"):
            items=scene.get("visual_items") or ["СТАРТ","ПРОЦЕСС","ФИНИШ"]
            x0=135; y0=630
            d.line((x0,y0,590,y0),fill=(95,110,130),width=10)
            for j,item in enumerate(items[:5]):
                x=x0+int(j*455/max(1,len(items[:5])-1))
                d.ellipse((x-24,y0-24,x+24,y0+24),fill=ac if j/max(1,len(items[:5])-1)<=progress else panel,outline=ac2,width=4)
                d.text((x,690),str(item)[:14],font=_vf(18,True),fill=fg,anchor="mm")
        elif not has_photo and kind in ("number","stat","fact"):
            value=str(scene.get("visual_label","01"))[:12]
            d.text((360,590),value,font=_vf(112,True),fill=ac2,anchor="mm",stroke_width=2,stroke_fill=bg)
            d.rounded_rectangle((190,690,530,700),radius=5,fill=ac)
            d.text((360,750),str((scene.get("visual_items") or ["ГЛАВНЫЙ ФАКТ"])[0])[:28],
                   font=_vf(22,True),fill=fg,anchor="mm")
        elif not has_photo:
            for j in range(4):
                y=425+j*90; x=130+int(math.sin(progress*6+j)*18)
                _vround(d,(x,y,590,y+55),(35,54,78),ac if j==int(progress*4)%4 else (80,95,115),16)
                d.ellipse((x+15,y+15,x+40,y+40),fill=ac2 if j%2 else ac)
                d.text((x+60,y+12),f"{j+1}. {['ФАКТ','ПРИЧИНА','РЕШЕНИЕ','РЕЗУЛЬТАТ'][j]}",font=_vf(22,True),fill=fg)
    caption=str(scene.get("onscreen") or scene.get("narration") or "")[:130]
    lines=_vwrap(d,caption,_vf(28,True),590)[:4]
    _vround(d,(38,940,682, min(1190,970+len(lines)*48)),(8,12,22),ac,22)
    y=968
    for line in lines:
        d.text((62,y),line,font=_vf(28,True),fill=fg); y+=46
    d.text((48,1218),f"{idx+1:02d} / {count:02d}",font=_vf(18,True),fill=ac2)
    d.rounded_rectangle((500,1223,672,1232),radius=5,fill=(65,72,90))
    d.rounded_rectangle((500,1223,500+int(172*progress),1232),radius=5,fill=ac)

def _vnormalise(data):
    if not isinstance(data,dict): raise ValueError("ИИ вернул не JSON-объект")
    scenes=data.get("scenes")
    if not isinstance(scenes,list): raise ValueError("В сценарии нет массива scenes")
    clean=[]
    for s in scenes[:8]:
        if not isinstance(s,dict): continue
        narration=re.sub(r"\s+"," ",str(s.get("narration") or "")).strip()
        if not narration: continue
        clean.append({"narration":narration[:500],"onscreen":str(s.get("onscreen") or narration)[:140],
          "visual_label":str(s.get("visual_label") or "КЛЮЧЕВОЙ МОМЕНТ")[:35],
          "visual_type":str(s.get("visual_type") or "diagram").lower().replace(" ","_")[:24],
          "visual_items":[str(x)[:30] for x in (s.get("visual_items") or [])[:5]],
          "visual_values":[max(1,min(100,int(x))) for x in (s.get("visual_values") or [35,65,48,88])[:5]],
          "visual_query":re.sub(r"[^\w\s-]", " ", str(s.get("visual_query") or ""), flags=re.UNICODE).strip()[:110]})
    if not clean: raise ValueError("Нет сцен с текстом озвучки")
    data["scenes"]=clean
    data["title"]=str(data.get("title") or "История, которую стоит досмотреть")[:85]
    data["style"]="story" if str(data.get("style","")).lower() in ("story","storytelling","history","история","мультфильм") else "infographic"
    return data

def _vffmpeg():
    exe=shutil.which("ffmpeg")
    if exe: return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception: raise RuntimeError("FFmpeg не найден: добавьте imageio-ffmpeg в requirements.txt")

def _vduration(path):
    p=subprocess.run([_vffmpeg(),"-i",path],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,timeout=25)
    m=re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)",p.stderr)
    return int(m.group(1))*3600+int(m.group(2))*60+float(m.group(3)) if m else 40.0


def _vcamera(im, progress, direction=1):
    """Мягкое движение камеры: медленный push-in и небольшой горизонтальный пан."""
    zoom=1.0+0.045*progress
    nw,nh=int(VW*zoom),int(VH*zoom)
    enlarged=im.resize((nw,nh),Image.Resampling.BICUBIC)
    maxx=max(0,nw-VW); maxy=max(0,nh-VH)
    x=int(maxx*(0.25+0.5*progress)) if direction>0 else int(maxx*(0.75-0.5*progress))
    y=int(maxy*(0.35+0.3*progress))
    return enlarged.crop((x,y,x+VW,y+VH))

def _vmake_audio_bed(path, duration, scene_count, seed=7):
    """Создаёт оригинальную тихую музыкальную подложку и короткие whoosh/chime акценты."""
    rate=22050
    total=max(1,int(duration*rate))
    rng=random.Random(seed)
    # Спокойная гармоническая подложка; без заимствованной музыки.
    notes=(110.0, 164.81, 220.0, 261.63)
    phases=[rng.random()*math.tau for _ in notes]
    samples=bytearray()
    for i in range(total):
        t=i/rate
        fade=min(1.0,t/1.2,max(0.0,(duration-t)/1.8))
        slow=0.72+0.28*math.sin(math.tau*0.075*t)
        pad=sum(math.sin(math.tau*f*t+p) for f,p in zip(notes,phases))/len(notes)
        # Gentle rhythmic pulse plus soft high shimmer.
        pulse=0.5+0.5*math.sin(math.tau*1.6*t)
        value=int(max(-1,min(1,(pad*0.055+math.sin(math.tau*440*t)*0.008*pulse)*fade))*32767)
        samples.extend(struct.pack("<h",value))
    with wave.open(path,"wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(rate); wf.writeframes(samples)

def _vwrite_sfx(path, duration, scene_count):
    """Короткие синтетические переходные whoosh и мягкие удары на границах сцен."""
    rate=22050; total=max(1,int(duration*rate)); audio=[0.0]*total
    rng=random.Random(scene_count*131)
    for k in range(1,scene_count):
        center=int((duration*k/scene_count)*rate)
        length=int(0.42*rate)
        for j in range(length):
            pos=center-length//2+j
            if 0<=pos<total:
                x=j/max(1,length-1)
                env=math.sin(math.pi*x)**2
                noise=(rng.random()*2-1)*0.12
                sweep=math.sin(math.tau*(180+620*x)*(j/rate))*0.20
                thump=math.sin(math.tau*72*(j/rate))*0.22*math.exp(-j/(rate*0.12))
                audio[pos]+=env*(noise+sweep)+thump
    frames=b"".join(struct.pack("<h",int(max(-1,min(1,v))*32767)) for v in audio)
    with wave.open(path,"wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(rate); wf.writeframes(frames)

def _vrender(data, voice_path, out_path):
    exe=_vffmpeg(); scenes=data["scenes"]; duration=max(3.0,_vduration(voice_path))
    weights=[max(1,min(2.5,len(x["narration"].split())/20)) for x in scenes]
    durations=[duration*w/sum(weights) for w in weights]
    bed_path=out_path.rsplit(".",1)[0]+"_bed.wav"
    sfx_path=out_path.rsplit(".",1)[0]+"_sfx.wav"
    _vmake_audio_bed(bed_path,duration,len(scenes),sum(map(ord,data["title"])))
    _vwrite_sfx(sfx_path,duration,len(scenes))
    for scene in scenes:
        asset = scene.get("asset") or {}
        asset_path = asset.get("path")
        if asset_path and os.path.exists(asset_path):
            try:
                with Image.open(asset_path) as source:
                    source.load()
                    target = (VW, VH) if data.get("style") == "story" else (576, 480)
                    prepared = ImageOps.fit(source.convert("RGB"), target,
                        method=Image.Resampling.LANCZOS, centering=(0.5, 0.48))
                    tint = (3, 7, 14) if data.get("style") == "story" else (7, 12, 20)
                    strength = 0.47 if data.get("style") == "story" else 0.16
                    scene["_asset_image"] = Image.blend(prepared, Image.new("RGB", target, tint), strength)
            except Exception as e:
                log.info("Cached photo could not be opened: %s", str(e)[:120])
    # Three audio layers: narration, custom ambient music bed and transition SFX.
    cmd=[exe,"-y","-f","rawvideo","-vcodec","rawvideo","-pix_fmt","rgb24","-s",f"{VW}x{VH}","-r",str(VFPS),"-i","-",
         "-i",voice_path,"-i",bed_path,"-i",sfx_path,
         "-filter_complex","[1:a]volume=1.0[v];[2:a]volume=0.52[m];[3:a]volume=0.75[s];[v][m][s]amix=inputs=3:duration=first:dropout_transition=2,alimiter=limit=0.95[a]",
         "-map","0:v:0","-map","[a]","-c:v","libx264","-preset","ultrafast","-crf","23","-pix_fmt","yuv420p","-r","30",
         "-c:a","aac","-b:a","160k","-shortest","-movflags","+faststart",out_path]
    proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    previous=None
    transition_frames=max(2,int(0.32*VFPS))
    try:
        for i,scene in enumerate(scenes):
            frames=max(1,int(durations[i]*VFPS))
            palette=PALETTES[(i+len(data["title"]))%len(PALETTES)]
            first=None
            for f in range(frames):
                progress=f/max(1,frames-1)
                im=Image.new("RGB",(VW,VH),palette[0])
                _vscene(im,scene,data["title"],palette,data["style"],i,len(scenes),progress)
                im=_vcamera(im,progress,1 if i%2==0 else -1)
                if first is None: first=im.copy()
                # Blend the previous scene's final frame into this scene's opening.
                if previous is not None and f<transition_frames:
                    alpha=(f+1)/transition_frames
                    im=Image.blend(previous,im,alpha)
                proc.stdin.write(im.tobytes())
            previous=im.copy()
        proc.stdin.close()
        err=proc.stderr.read().decode("utf-8","ignore")[-2200:]
        rc=proc.wait(timeout=300)
        if rc: raise RuntimeError("FFmpeg: "+err[-900:])
    except Exception:
        with contextlib.suppress(Exception): proc.kill()
        raise
    finally:
        for extra in (bed_path,sfx_path):
            with contextlib.suppress(OSError): os.remove(extra)
    if not os.path.exists(out_path) or os.path.getsize(out_path)<100000: raise RuntimeError("Видео не создано")
    return out_path

async def create_video_from_prompt(chat_id:int,prompt:str):
    os.makedirs(TMP_DIR,exist_ok=True)
    tag=f"{chat_id}_{int(time.time())}"
    vp=os.path.join(TMP_DIR,f"voice_{tag}.mp3"); op=os.path.join(TMP_DIR,f"video_{tag}.mp4")
    msg=await BOT.send_message(chat_id,"🧠 Создаю идею и раскадровку…")
    try:
        system=("Ты режиссёр вертикальных TikTok-видео и motion-дизайнер. Напиши оригинальный сценарий на русском, "
        "5-8 сцен, озвучка 35-55 секунд. Верни только JSON: "
        '{"title":"заголовок","style":"infographic или story","scenes":['
        '{"narration":"текст диктора","onscreen":"короткий экранный текст","visual_label":"подпись визуала",'
        ' "visual_type":"photo, pitbike, engine, helmet, tire, suspension, rider, track, timer, steps, chart, comparison, timeline, number или diagram",'
        '"visual_items":["пункт 1","пункт 2"],"visual_values":[30,70],'
        '"visual_query":"short English photo search phrase"}]}. '
         "История/сюжет/страшилка — style story. Обучение/объяснение/топ — infographic. "
        "Подбирай visual_type под смысл каждой сцены: comparison для сравнений, timeline для этапов, "
        "number для сильной цифры, pitbike для общего вида мотоцикла, engine для устройства двигателя, "
        "helmet для экипировки, tire для колеса, suspension для подвески, rider для райдера, track для трассы, "
        "photo для настоящего фотокадра, steps для инструкции. Для каждой сцены указывай visual_query — короткий точный поисковый запрос на английском "
        "для реальной фотографии по смыслу сцены (например: red pit bike side view, motocross suspension close up). "
        "Каждый visual_query должен оставаться в мото-тематике. Не запрашивай логотипы, водяные знаки или изображения с текстом. "
        "Визуал каждой сцены должен соответствовать её конкретной мысли. "
        "Для мото-тем не выдумывай технические факты. Не повторяй мысли между сценами.")
        raw=await ai_ask("ТЕМА: "+prompt[:450]+"\nСделай сценарий.",system=system,max_tokens=1700)
        data=_vnormalise(parse_json(raw))
        await msg.edit_text("🖼 Подбираю реальные фотографии деталей, мотоциклов и трасс…")
        photo_count = await _vprepare_assets(data)
        await msg.edit_text(f"🎙 Материалы готовы ({photo_count} фото). Создаю озвучку и анимирую сцены…")
        await synth(" ".join(s["narration"] for s in data["scenes"]),vp)
        await asyncio.to_thread(_vrender,data,vp,op)
        await msg.edit_text("📤 Ролик готов, отправляю…")
        source_lines=[]
        source_seen=set()
        for scene in data["scenes"]:
            asset=scene.get("asset") or {}
            page_url=asset.get("page_url")
            if page_url and page_url not in source_seen:
                source_seen.add(page_url)
                source_lines.append(f"• {esc(asset.get('title','Фото'))} — {esc(asset.get('credit','автор'))}, "
                    f"{esc(asset.get('license','лицензия'))}: {esc(page_url)}" +
                    (f" | {esc(asset.get('license_url'))}" if asset.get("license_url") else ""))
        caption=f"🎬 <b>{esc(data['title'])}</b>\nСтиль: {'история' if data['style']=='story' else 'инфографика'} | сцен: {len(data['scenes'])}"
        if source_lines:
            header = "\n\n<b>Источники фотографий и лицензии:</b>"
            caption += header
            for source_line in source_lines[:5]:
                if len(caption) + len(source_line) + 1 > 1024:
                    break
                caption += "\n" + source_line
        await BOT.send_video(chat_id,FSInputFile(op,filename="DANIL_IRBIS.mp4"),caption=caption)
        await msg.delete()
    except Exception as e:
        log.exception("video_engine")
        with contextlib.suppress(Exception): await msg.edit_text("❌ Ошибка создания: "+esc(str(e))[:650])
    finally:
        for path in (vp,op,op.rsplit(".",1)[0]+"_bed.wav",op.rsplit(".",1)[0]+"_sfx.wav"):
            with contextlib.suppress(OSError): os.remove(path)

# ───────────────────────── ПУБЛИКАЦИЯ (publisher) ─────────────────────────
def cookies_to_state(raw: str) -> dict:
    data = json.loads(raw)
    if isinstance(data, dict) and "cookies" in data:
        return data
    if not isinstance(data, list):
        raise ValueError("ожидается JSON-список cookies")
    ss = {"no_restriction": "None", "none": "None", "lax": "Lax", "strict": "Strict"}
    out = []
    for c in data:
        if not c.get("name") or "tiktok" not in str(c.get("domain", "")):
            continue
        item = {"name": c["name"], "value": c.get("value", ""), "domain": c["domain"], "path": c.get("path", "/"),
                "secure": bool(c.get("secure", True)), "httpOnly": bool(c.get("httpOnly", False)),
                "sameSite": ss.get(str(c.get("sameSite", "")).lower(), "Lax")}
        exp = c.get("expirationDate") or c.get("expires")
        if exp and not c.get("session"):
            item["expires"] = float(exp)
        out.append(item)
    if not out:
        raise ValueError("в файле нет cookies домена tiktok.com")
    return {"cookies": out, "origins": []}


async def _find_frame(page, selector, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        for fr in page.frames:
            with contextlib.suppress(Exception):
                if await fr.locator(selector).count():
                    return fr
        await asyncio.sleep(1)
    raise TikTokError(f"не найден элемент страницы: {selector}")


async def tt_session_shot():
    if not os.path.exists(SESSION_FILE):
        raise TikTokError("сессии нет: войдите по QR или загрузите cookies")
    async with chromium(SESSION_FILE) as ctx:
        page = await ctx.new_page()
        await page.goto("https://www.tiktok.com/tiktokstudio/upload?from=webapp", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)
        ok = "login" not in page.url
        return ok, await page.screenshot(type="jpeg", quality=60)


async def tt_upload(path: str, caption: str):
    if not os.path.exists(SESSION_FILE):
        raise TikTokError("нет сессии TikTok")
    async with chromium(SESSION_FILE) as ctx:
        page = await ctx.new_page()
        await page.goto("https://www.tiktok.com/tiktokstudio/upload?from=webapp", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(4000)
        if "login" in page.url:
            raise TikTokError("сессия недействительна — войдите заново")
        fr = await _find_frame(page, 'input[type="file"]')
        await fr.locator('input[type="file"]').first.set_input_files(path)
        editor = await _find_frame(page, 'div[contenteditable="true"]', 90)
        ed = editor.locator('div[contenteditable="true"]').first
        await ed.click()
        await page.keyboard.press("Control+A")
        await page.keyboard.press("Delete")
        await page.keyboard.type(caption, delay=15)
        btn_sel = 'button[data-e2e="post_video_button"], button:has-text("Опубликовать"), button:has-text("Post")'
        end, ready = time.time() + 240, False
        while time.time() < end:  # ждём окончания загрузки файла
            with contextlib.suppress(Exception):
                for f in page.frames:
                    b = f.locator(btn_sel).first
                    if await b.count() and await b.is_enabled() and (await b.get_attribute("aria-disabled")) != "true":
                        ready = True
                        await b.click()
                        break
            if ready:
                break
            await asyncio.sleep(3)
        if not ready:
            return False, await page.screenshot(type="jpeg", quality=60)
        await page.wait_for_timeout(3000)
        for f in page.frames:  # возможное окно подтверждения
            with contextlib.suppress(Exception):
                b = f.locator('button:has-text("Опубликовать сейчас"), button:has-text("Post now")').first
                if await b.count():
                    await b.click()
        done = False
        end = time.time() + 60
        while time.time() < end and not done:
            if "tiktokstudio/content" in page.url:
                done = True
                break
            body = (await page.inner_text("body")).lower()
            done = any(k in body for k in ("video published", "видео опубликовано", "manage your posts", "управление публикациями"))
            await asyncio.sleep(3)
        with contextlib.suppress(Exception):
            await ctx.storage_state(path=SESSION_FILE)
        return done, await page.screenshot(type="jpeg", quality=60)


async def tt_qr_login():
    """Вход по QR: шлёт админу скриншоты, ждёт cookie sessionid до 2 минут."""
    async with chromium() as ctx:
        page = await ctx.new_page()
        await page.goto("https://www.tiktok.com/login/qrcode", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(4000)
        await _captcha(page)
        await BOT.send_photo(ADMIN_ID, BufferedInputFile(await page.screenshot(type="jpeg", quality=70), "qr.jpg"),
                             caption="📱 Откройте TikTok → профиль → сканер и отсканируйте QR. Жду до 2 минут.")
        for i in range(12):
            await asyncio.sleep(10)
            if any(c["name"] == "sessionid" for c in await ctx.cookies()):
                await ctx.storage_state(path=SESSION_FILE)
                return True
            if i % 3 == 2:
                await BOT.send_photo(ADMIN_ID, BufferedInputFile(await page.screenshot(type="jpeg", quality=70), "qr.jpg"), caption="QR обновлён")
        return False


async def do_publish(job_id: int, chat_id: int):
    row = (await DB.fetch("SELECT file_id, caption FROM jobs WHERE job_id=?", (job_id,)))[0]
    file_id, caption = row
    path = os.path.join(TMP_DIR, f"job_{job_id}.mp4")
    try:
        await BOT.send_message(chat_id, "⏳ Скачиваю видео…")
        await BOT.download(file_id, destination=path)
        await BOT.send_message(chat_id, "⏳ Загружаю в TikTok Studio (до 5 минут)…")
        ok, shot = await asyncio.wait_for(tt_upload(path, caption), 420)
        status = "published" if ok else "unconfirmed"
        await DB.run("UPDATE jobs SET status=? WHERE job_id=?", (status, job_id))
        await DB.run("INSERT INTO publications(job_id,caption,status) VALUES(?,?,?)", (job_id, caption, status))
        await BOT.send_photo(chat_id, BufferedInputFile(shot, "result.jpg"),
                             caption="✅ Опубликовано" if ok else "⚠️ Успех не подтверждён — проверьте скриншот и аккаунт вручную")
    except Exception as e:
        log.exception("publish")
        await DB.run("UPDATE jobs SET status='error' WHERE job_id=?", (job_id,))
        msg = str(e)
        if "too big" in msg.lower():
            msg = "Telegram не отдаёт боту файлы больше 20 МБ. Сожмите видео."
        await BOT.send_message(chat_id, f"❌ Ошибка публикации: {esc(msg)[:300]}")
    finally:
        with contextlib.suppress(OSError):
            os.remove(path)


# ───────────────────────── ДОСТУП ─────────────────────────
class Guard(BaseMiddleware):
    async def __call__(self, handler, event, data):
        cp = getattr(event, "channel_post", None)
        if cp is not None:  # сообщения из канала-связки
            return await handler(event, data) if cp.chat.id == LINK_CHAT_ID else None
        user = data.get("event_from_user")
        if user and user.id == ADMIN_ID:
            return await handler(event, data)
        log.warning("доступ запрещён: %s", getattr(user, "id", None))


# ───────────────────────── ОСНОВНОЙ БОТ ─────────────────────────
PENDING: dict = {}
LAST_VIDEO: dict = {}
PONGS: dict = {}
HOME = "🏍 <b>DANIL IRBIS</b>\nAI-студия мото-контента. Выберите действие:"
MENU = [("🎬 Создать видео", "create"), ("💡 Генерация идей", "ideas"), ("🔥 Поиск трендов", "trends"),
        ("📊 Аналитика TikTok", "analytics"), ("🗂 База видео", "videodb"), ("📚 База идей", "ideadb"),
        ("⚙️ Видеодвижок", "engine"), ("🔐 TikTok-сессия", "session"), ("🛠 Настройки", "settings"),
        ("📈 Статистика", "stats")]
NOT_READY = {"ideas": "генератор идей", "ideadb": "база идей"}


def main_kb():
    rows = [[(MENU[i][0], "m:" + MENU[i][1]), (MENU[i + 1][0], "m:" + MENU[i + 1][1])] for i in range(0, len(MENU), 2)]
    markup = kb(rows)
    url = os.getenv("WEBAPP_URL", "").strip()
    if url.startswith("https://"):
        markup.inline_keyboard.insert(0, [InlineKeyboardButton(text="🚀 Открыть IRBIS Studio", web_app=WebAppInfo(url=url))])
    return markup


def studio_kb():
    url = os.getenv("WEBAPP_URL", "").strip()
    if url.startswith("https://"):
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🚀 Открыть IRBIS Studio", web_app=WebAppInfo(url=url))],
                                                       [InlineKeyboardButton(text="⌨️ Создать в чате", callback_data="m:create")]])
    return kb([[ ("⌨️ Создать видео", "m:create")], BACK])


async def v_trends():
    rows = [[(PRESETS[k][0], "s:" + k) for k in ks] for ks in (["pit", "end"], ["crs", "rev"], ["rep", "cmp"], ["sto", "fun"])]
    rows += [[("✍️ Свой запрос", "s:custom")], BACK]
    return "🔥 <b>Поиск трендов</b>\nВыберите тему. До 25 видео за цикл, только мото-контент.", kb(rows)


async def v_videodb():
    rows = await DB.fetch("SELECT author, category, topic, plays, url FROM videos WHERE category!='excluded' ORDER BY id DESC LIMIT 10")
    if not rows:
        return "🗂 <b>База видео</b>\nПока пусто. Запустите поиск трендов.", kb([BACK])
    t = "🗂 <b>Последние мото-видео</b>\n\n" + "\n\n".join(
        f"• <b>{esc(c or '-')}</b> · @{esc(a or '?')} · {p or 0} просм.\n{esc((tp or '')[:90])}\n{esc(u)}" for a, c, tp, p, u in rows)
    return t, kb([BACK])


async def v_analytics():
    cats = await DB.fetch("SELECT category, COUNT(*) FROM videos WHERE category!='excluded' GROUP BY category ORDER BY 2 DESC")
    trs = await DB.fetch("SELECT title, summary FROM trends ORDER BY id DESC LIMIT 5")
    t = "📊 <b>Аналитика</b>\n\n"
    t += ("<b>По категориям:</b>\n" + "\n".join(f"• {esc(c)}: {n}" for c, n in cats)) if cats else "Видео ещё не анализировались."
    if trs:
        t += "\n\n<b>Последние тренды:</b>\n" + "\n\n".join(f"🔹 <b>{esc(a)}</b>\n{esc(b)}" for a, b in trs)
    return t, kb([BACK])


async def v_engine():
    _, rate, vol = await voice_settings()
    profile = voice_profile(await DB.get("voice_profile", "calm_m1"))
    t = (f"🎬 <b>IRBIS VIDEO ENGINE</b>\nВертикальные ролики 9:16: инфографика, истории, сцены, анимация, озвучка и музыка.\n\n"
         f"Голос: <b>{profile['name']}</b> · {profile['gender']} | скорость: {rate:+d}% | громкость: {vol:+d}%")
    return t, kb([[ ("🚀 Открыть IRBIS Studio", "m:create")],
                  [("⏪ Медленнее", "v:r-"), ("⏩ Быстрее", "v:r+")],
                  [("🔉 Тише", "v:v-"), ("🔊 Громче", "v:v+")], [ ("🎙 Тест озвучки", "v:test")], BACK])

async def v_session():
    return ("🔐 <b>TikTok-сессия</b>\nПубликация вынесена в отдельный контейнер (бот-публикатор), чтобы не расходовать RAM здесь.\n"
            f"Канал-связка: {'✅ задан' if LINK_CHAT_ID else '❌ LINK_CHAT_ID не задан'}\n\n"
            "Отправьте мне видеофайл — предложу описание и передам публикатору.",
            kb([[("🔗 Проверить связь с публикатором", "p:ping")], BACK]))


async def v_settings():
    t = ("🛠 <b>Диагностика</b>\n"
         f"OpenRouter: {'✅' if OR_KEY else '❌'}   Groq: {'✅' if GROQ_KEY else '❌'}   Gemini: {'✅' if GEMINI_KEY else '❌'}\n"
         f"Модели (текст): {esc(', '.join(OR_TEXT)[:150])}\nМодели (зрение): {esc(', '.join(OR_VISION)[:150])}\n"
         f"Связка с публикатором: {'✅' if LINK_CHAT_ID else '❌'}\n"
         "Автоматическое расписание появится в этапе 10.")
    return t, kb([[("💾 Резервная копия БД", "b:db")], BACK])


async def v_stats():
    c = {k: (await DB.fetch(q))[0][0] for k, q in {
        "v": "SELECT COUNT(*) FROM videos WHERE category!='excluded'", "x": "SELECT COUNT(*) FROM videos WHERE category='excluded'",
        "t": "SELECT COUNT(*) FROM trends", "p": "SELECT COUNT(*) FROM publications"}.items()}
    return (f"📈 <b>Статистика</b>\nМото-видео: {c['v']}\nОтсеяно: {c['x']}\nТрендов: {c['t']}\nПубликаций: {c['p']}", kb([BACK]))


VIEWS = {"trends": v_trends, "videodb": v_videodb, "analytics": v_analytics, "engine": v_engine,
         "session": v_session, "settings": v_settings, "stats": v_stats}


async def launch_cycle(chat_id: int, msg_id: int | None, query: str):
    if RUNNING["cycle"]:
        await BOT.send_message(chat_id, "⏳ Цикл уже выполняется, дождитесь окончания.")
        return
    RUNNING["cycle"] = True
    if msg_id is None:
        msg_id = (await BOT.send_message(chat_id, "🔎 Запуск…")).message_id
    spawn(trend_cycle(chat_id, msg_id, query), "trend_cycle", 2400)


def build_main_router() -> Router:
    r = Router()

    @r.message(CommandStart())
    @r.message(Command("menu"))
    async def start(m: Message):
        PENDING.pop(m.from_user.id, None)
        await m.answer(HOME, reply_markup=main_kb())

    @r.message(Command("voice"))
    async def voice_cmd(m: Message):
        txt = (m.text or "").partition(" ")[2].strip()
        if not txt:
            return await m.answer("Использование: /voice текст для озвучки")
        await send_voice(m, txt)

    async def send_voice(m: Message, txt: str):
        os.makedirs(TMP_DIR, exist_ok=True)
        path = os.path.join(TMP_DIR, f"voice_{m.message_id}.mp3")
        try:
            await synth(txt[:1500], path)
            await m.answer_audio(FSInputFile(path, filename="voice.mp3"), caption="🎙 Озвучка готова")
        except Exception as e:
            log.exception("tts")
            await m.answer(f"❌ Озвучка не выполнена: {esc(str(e))[:200]}")
        finally:
            with contextlib.suppress(OSError):
                os.remove(path)

    @r.callback_query(F.data.startswith("m:"))
    async def menu_cb(c: CallbackQuery):
        PENDING.pop(c.from_user.id, None)
        key = c.data[2:]
        if key == "home":
            text, markup = HOME, main_kb()
        elif key == "create":
            text, markup = ("🚀 <b>IRBIS Studio</b>\nОткройте мини-приложение: задайте тему, выберите формат, прослушайте 10 вариантов озвучки и запустите создание ролика.\n\nЕсли Mini App ещё не подключён, используйте создание через чат.", studio_kb())
        elif key in VIEWS:
            text, markup = await VIEWS[key]()
        else:
            text, markup = f"⏳ Раздел ещё не реализован: {NOT_READY.get(key, 'позже')}.\nКнопка пока ничего не выполняет.", kb([BACK])
        with contextlib.suppress(Exception):
            await c.message.edit_text(text, reply_markup=markup, disable_web_page_preview=True)
        await c.answer()

    @r.callback_query(F.data.startswith("s:"))
    async def search_cb(c: CallbackQuery):
        key = c.data[2:]
        if key == "custom":
            PENDING[c.from_user.id] = ("query", None)
            await c.message.edit_text("✍️ Отправьте поисковый запрос одним сообщением.", reply_markup=kb([BACK]))
            return await c.answer()
        await c.answer()
        await launch_cycle(c.message.chat.id, c.message.message_id, PRESETS[key][1])

    @r.callback_query(F.data.startswith("v:"))
    async def voice_cb(c: CallbackQuery):
        a = c.data[2:]
        v, rate, vol = await voice_settings()
        if a == "voice":
            await DB.put("voice", VOICES[(VOICES.index(v) + 1) % len(VOICES)])
        elif a in ("r+", "r-"):
            await DB.put("rate", max(-50, min(50, rate + (10 if a == "r+" else -10))))
        elif a in ("v+", "v-"):
            await DB.put("volume", max(-50, min(50, vol + (10 if a == "v+" else -10))))
        elif a == "test":
            PENDING[c.from_user.id] = ("voice", None)
            await c.message.edit_text("🎙 Отправьте текст — озвучу выбранным голосом.", reply_markup=kb([BACK]))
            return await c.answer()
        text, markup = await v_engine()
        with contextlib.suppress(Exception):
            await c.message.edit_text(text, reply_markup=markup)
        await c.answer()

    @r.callback_query(F.data == "b:db")
    async def backup_cb(c: CallbackQuery):
        await c.answer(f"Создано: {await DB.backup()}", show_alert=True)

    # ── видео → описание → публикатор
    @r.message(F.video | (F.document & F.document.mime_type.startswith("video/")))
    async def got_video(m: Message):
        f = m.video or m.document
        LAST_VIDEO[m.from_user.id] = {"file_id": f.file_id, "hint": m.caption or "", "caption": m.caption or ""}
        await m.answer("🎬 Видео получено.", reply_markup=kb([[("🧠 Описание и хештеги", "p:gen")], [("✏️ Своё описание", "p:edit")],
                                                              [("📤 Передать на публикацию", "p:send")]]))

    @r.callback_query(F.data.startswith("p:"))
    async def pub_cb(c: CallbackQuery):
        a, uid = c.data[2:], c.from_user.id
        lv = LAST_VIDEO.get(uid)
        if a == "ping":
            if not LINK_CHAT_ID:
                return await c.answer("LINK_CHAT_ID не задан", show_alert=True)
            tag = str(int(time.time()))
            PONGS[tag] = asyncio.Event()
            await c.answer("Проверяю…")
            try:
                await BOT.send_message(LINK_CHAT_ID, f"IRBIS_PING {tag}")
                await asyncio.wait_for(PONGS[tag].wait(), 20)
                await c.message.answer("✅ Публикатор отвечает, связь работает.")
            except asyncio.TimeoutError:
                await c.message.answer("❌ Публикатор не ответил за 20 с. Проверьте: контейнер запущен с ROLE=publisher, "
                                       "оба бота — админы канала, LINK_CHAT_ID одинаковый.")
            except Exception as e:
                await c.message.answer(f"❌ Не могу писать в канал: {esc(str(e))[:200]}")
            finally:
                PONGS.pop(tag, None)
            return
        if not lv:
            return await c.answer("Сначала отправьте видеофайл", show_alert=True)
        if a == "gen":
            await c.answer("Генерирую…")
            try:
                txt = await ai_ask("Напиши описание для TikTok-ролика про мотоциклы на русском: цепляющая фраза до 120 символов "
                                   f"и 6–8 хештегов. Тема/подсказка: {lv['hint'] or 'мото-контент'}. Только текст описания.", max_tokens=300)
                lv["caption"] = txt.strip()[:700]
                await c.message.answer(f"📝 <b>Описание:</b>\n\n{esc(lv['caption'])}\n\nМожно прислать своё через «✏️ Своё описание».",
                                       reply_markup=kb([[("✏️ Своё описание", "p:edit")], [("📤 Передать на публикацию", "p:send")]]))
            except AIError as e:
                await c.message.answer(f"❌ ИИ недоступен: {esc(str(e))[:250]}")
        elif a == "edit":
            PENDING[uid] = ("caption", None)
            await c.message.answer("✏️ Отправьте текст описания одним сообщением.")
            await c.answer()
        elif a == "send":
            if not LINK_CHAT_ID:
                return await c.answer("LINK_CHAT_ID не задан", show_alert=True)
            if not lv["caption"]:
                return await c.answer("Сначала создайте описание", show_alert=True)
            try:
                payload = "IRBIS_JOB " + json.dumps({"caption": lv["caption"][:700]}, ensure_ascii=False)
                await BOT.send_video(LINK_CHAT_ID, lv["file_id"], caption=payload[:1024])
                await c.message.answer("📤 Передано публикатору. Подтверждение публикации — в боте-публикаторе.")
            except Exception as e:
                await c.message.answer(f"❌ Не удалось передать: {esc(str(e))[:250]}")
            await c.answer()

    @r.channel_post(F.text.startswith("IRBIS_PONG"))
    async def pong(m: Message):
        ev = PONGS.get((m.text or "").split(" ", 1)[-1].strip())
        if ev:
            ev.set()

    @r.message(F.text & ~F.text.startswith("/"))
    async def text_in(m: Message):
        p = PENDING.pop(m.from_user.id, None)
        if not p:
            return await m.answer("Откройте меню: /menu")
        kind = p[0]
        if kind == "query":
            await launch_cycle(m.chat.id, None, m.text.strip()[:100])
        elif kind == "create_prompt":
            prompt = m.text.strip()[:500]
            if len(prompt) < 4:
                return await m.answer("Напишите тему немного подробнее.")
            spawn(create_video_from_prompt(m.chat.id, prompt), "create_video", 1200)
            await m.answer("🚀 Создание запущено. Готовый ролик появится здесь.")
        elif kind == "voice":
            await send_voice(m, m.text)
        elif kind == "caption":
            lv = LAST_VIDEO.get(m.from_user.id)
            if lv:
                lv["caption"] = m.text.strip()[:700]
                await m.answer("✅ Описание сохранено.", reply_markup=kb([[("📤 Передать на публикацию", "p:send")]]))

    return r


# ───────────────────────── БОТ-ПУБЛИКАТОР ─────────────────────────
def build_pub_router() -> Router:
    r = Router()
    menu = kb([[("📸 Проверить сессию", "t:shot")], [("📱 Вход по QR", "t:qr")], [("🍪 Как загрузить cookies", "t:ck")]])

    @r.message(CommandStart())
    @r.message(Command("menu"))
    async def start(m: Message):
        sess = "✅ сохранена" if os.path.exists(SESSION_FILE) else "❌ нет"
        await m.answer(f"📤 <b>IRBIS Publisher</b>\nСессия TikTok: {sess}\n\nВидео приходят сюда от основного бота и публикуются "
                       "только после вашего подтверждения.", reply_markup=menu)

    @r.channel_post(F.text.startswith("IRBIS_PING"))
    async def ping(m: Message):
        await BOT.send_message(LINK_CHAT_ID, "IRBIS_PONG " + (m.text or "").split(" ", 1)[-1].strip())

    @r.channel_post(F.video)
    async def job_in(m: Message):
        cap = m.caption or ""
        if not cap.startswith("IRBIS_JOB"):
            return
        try:
            caption = str(json.loads(cap[len("IRBIS_JOB"):].strip()).get("caption", ""))
        except Exception:
            caption = ""
        await DB.run("INSERT OR REPLACE INTO jobs(job_id,file_id,caption,status) VALUES(?,?,?,'new')", (m.message_id, m.video.file_id, caption))
        await BOT.send_video(ADMIN_ID, m.video.file_id, caption=f"📥 <b>Ролик на публикацию</b>\n\n{esc(caption)}",
                             reply_markup=kb([[("✅ Опубликовать", f"pub:ok:{m.message_id}"), ("❌ Отмена", f"pub:no:{m.message_id}")]]))

    @r.callback_query(F.data.startswith("pub:"))
    async def pub_cb(c: CallbackQuery):
        _, act, jid = c.data.split(":")
        jid = int(jid)
        row = await DB.fetch("SELECT status FROM jobs WHERE job_id=?", (jid,))
        if not row or row[0][0] != "new":
            return await c.answer("Задание уже обработано", show_alert=True)
        if act == "no":
            await DB.run("UPDATE jobs SET status='cancelled' WHERE job_id=?", (jid,))
            await c.message.edit_reply_markup(reply_markup=None)
            return await c.answer("Отменено")
        await DB.run("UPDATE jobs SET status='running' WHERE job_id=?", (jid,))
        await c.message.edit_reply_markup(reply_markup=None)
        await c.answer("Запущено")
        spawn(do_publish(jid, c.message.chat.id), f"publish {jid}", 600)

    @r.callback_query(F.data.startswith("t:"))
    async def tools_cb(c: CallbackQuery):
        a = c.data[2:]
        await c.answer()
        if a == "ck":
            return await c.message.answer("🍪 Войдите в TikTok в обычном браузере, экспортируйте cookies расширением Cookie-Editor "
                                          "(Export → JSON) и отправьте мне файл .json. Альтернатива — «Вход по QR».")
        if a == "shot":
            await c.message.answer("⏳ Открываю TikTok Studio…")
            try:
                ok, shot = await asyncio.wait_for(tt_session_shot(), 120)
                await c.message.answer_photo(BufferedInputFile(shot, "s.jpg"), caption="✅ Сессия активна" if ok else "❌ Сессия не активна (редирект на вход)")
            except Exception as e:
                await c.message.answer(f"❌ {esc(str(e))[:300]}")
        elif a == "qr":
            await c.message.answer("⏳ Открываю страницу входа…")
            try:
                ok = await asyncio.wait_for(tt_qr_login(), 200)
                await c.message.answer("✅ Вход выполнен, сессия сохранена." if ok else "❌ QR не был отсканирован вовремя.")
            except Exception as e:
                await c.message.answer(f"❌ {esc(str(e))[:300]}")

    @r.message(F.document & F.document.file_name.endswith(".json"))
    async def cookies_in(m: Message):
        try:
            buf = await BOT.download(m.document.file_id)
            state = cookies_to_state(buf.read().decode("utf-8"))
            os.makedirs("data", exist_ok=True)
            with open(SESSION_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f)
            await m.answer(f"✅ Сохранено cookies: {len(state['cookies'])}. Нажмите «Проверить сессию».")
        except Exception as e:
            await m.answer(f"❌ Файл не принят: {esc(str(e))[:200]}")
        finally:
            with contextlib.suppress(Exception):
                await m.delete()  # cookies — секрет, не оставляем в чате

    return r


# ───────────────────────── TELEGRAM MINI APP: IRBIS STUDIO ─────────────────────────
WEBAPP_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "miniapp.html")

def _valid_webapp_init_data(init_data: str) -> dict:
    """Validate Telegram WebApp initData using bot token; never trust client user_id."""
    if not init_data or not BOT_TOKEN:
        raise ValueError("Нет Telegram initData")
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    received = pairs.pop("hash", "")
    if not received:
        raise ValueError("Отсутствует подпись Telegram")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    calculated = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calculated, received):
        raise ValueError("Подпись Telegram не прошла проверку")
    auth_date = int(pairs.get("auth_date", "0") or 0)
    if abs(time.time() - auth_date) > 86400:
        raise ValueError("Сессия Mini App устарела. Закройте и откройте приложение снова")
    user = json.loads(pairs.get("user", "{}"))
    if not user.get("id"):
        raise ValueError("Telegram не передал пользователя")
    return user

async def _webapp_user(request):
    body = await request.json()
    user = _valid_webapp_init_data(str(body.get("initData", "")))
    return user, body

async def _studio_index(request):
    if not os.path.isfile(WEBAPP_HTML):
        raise aiohttp.web.HTTPNotFound(text="miniapp.html not found")
    return aiohttp.web.FileResponse(WEBAPP_HTML)

async def _studio_config(request):
    try:
        user = _valid_webapp_init_data(request.headers.get("X-Telegram-Init-Data", ""))
        if int(user.get("id", 0)) != ADMIN_ID:
            raise ValueError("Доступ к IRBIS Studio закрыт")
        selected = await DB.get("voice_profile", "calm_m1")
        return aiohttp.web.json_response({"ok": True, "user": user.get("first_name", "Rider"),
            "selected": selected, "voices": [{k:v for k,v in x.items() if k != "voice"} for x in VOICE_PROFILES]})
    except Exception as e:
        return aiohttp.web.json_response({"ok":False,"error":str(e)},status=401)

async def _studio_preview(request):
    try:
        user, body = await _webapp_user(request)
        if int(user.get("id", 0)) != ADMIN_ID:
            raise ValueError("Доступ к IRBIS Studio закрыт")
        profile = voice_profile(str(body.get("voice", "calm_m1")))
        sample = str(body.get("text", "Почувствуй атмосферу дороги. Каждый поворот — новая история, каждый километр — новый опыт."))[:260]
        if len(sample.strip()) < 4: raise ValueError("Добавьте текст для прослушивания")
        os.makedirs(TMP_DIR, exist_ok=True)
        path = os.path.join(TMP_DIR, f"preview_{user['id']}_{profile['id']}_{int(time.time()*1000)}.mp3")
        await edge_tts.Communicate(sample, profile["voice"], rate=profile["rate"], pitch=profile["pitch"]).save(path)
        return aiohttp.web.FileResponse(path, headers={"Content-Type":"audio/mpeg", "Cache-Control":"no-store"})
    except Exception as e:
        return aiohttp.web.json_response({"ok":False,"error":str(e)[:240]},status=400)

async def _studio_create(request):
    try:
        user, body = await _webapp_user(request)
        if int(user.get("id", 0)) != ADMIN_ID:
            raise ValueError("Доступ к IRBIS Studio закрыт")
        prompt = str(body.get("prompt", "")).strip()[:450]
        if len(prompt) < 5: raise ValueError("Опишите тему ролика хотя бы в 5 символах")
        profile = voice_profile(str(body.get("voice", "calm_m1")))
        style = str(body.get("style", "auto"))
        if style not in ("auto", "infographic", "story"): style = "auto"
        # Save selected voice for existing renderer, and pass style hint through prompt.
        await DB.put("voice_profile", profile["id"])
        if style == "story": prompt = "Сделай кинематографичную историю/сюжет. " + prompt
        elif style == "infographic": prompt = "Сделай обучающую инфографику с фактами и пошаговыми сценами. " + prompt
        spawn(create_video_from_prompt(int(user["id"]), prompt), f"miniapp_video_{user['id']}", 1200)
        return aiohttp.web.json_response({"ok":True,"message":"Создание запущено. Готовое видео придёт в этот Telegram-чат."})
    except Exception as e:
        return aiohttp.web.json_response({"ok":False,"error":str(e)[:240]},status=400)

async def start_studio_server():
    if ROLE != "main": return None
    app = aiohttp.web.Application(client_max_size=1024*1024)
    app.router.add_get("/", _studio_index)
    app.router.add_get("/api/config", _studio_config)
    app.router.add_post("/api/preview", _studio_preview)
    app.router.add_post("/api/create", _studio_create)
    runner = aiohttp.web.AppRunner(app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "0.0.0.0", _int("WEBAPP_PORT") or 8080)
    await site.start()
    log.info("IRBIS Studio web server started on port %s", _int("WEBAPP_PORT") or 8080)
    return runner

# ───────────────────────── ЗАПУСК ─────────────────────────
async def main():
    global BOT
    setup_logging()
    if not BOT_TOKEN or not ADMIN_ID:
        raise SystemExit("Не заданы BOT_TOKEN_MAIN/BOT_TOKEN_PUBLISHER и ADMIN_ID (.env или переменные Bothost)")
    if ROLE not in ("main", "publisher"):
        raise SystemExit("ROLE должен быть main или publisher")
    shutil.rmtree(TMP_DIR, ignore_errors=True)
    os.makedirs(TMP_DIR, exist_ok=True)
    await DB.init()
    BOT = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.update.outer_middleware(Guard())
    dp.include_router(build_pub_router() if ROLE == "publisher" else build_main_router())
    studio_runner = await start_studio_server()
    try:
        log.info("DANIL IRBIS started, ROLE=%s", ROLE)
        await dp.start_polling(BOT)
    finally:
        if studio_runner:
            await studio_runner.cleanup()
        await DB.close()
        await BOT.session.close()
        shutil.rmtree(TMP_DIR, ignore_errors=True)


if __name__ == "__main__":
    ensure_chromium()
    asyncio.run(main())
