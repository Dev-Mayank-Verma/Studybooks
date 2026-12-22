"""OmegaX pipeline: source channel scan -> bypass -> PDF -> rename -> file-bot link -> dest channel post.

Chalane ke liye: API_ID, API_HASH, SESSION_STRING (Pyrogram user session) + AI_KEY chahiye.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
import uuid
from pathlib import Path

from pyrogram import Client, filters
from pyrogram.enums import ChatAction, ChatType
from pyrogram.errors import FloodWait, RPCError
from pyrogram.handlers import MessageHandler
from pyrogram.types import Message

import brain
import parsing
from db import Store

VERSION = "1.0.0"
BUILD_STAMP = "2026-12-23"


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


API_ID = env_int("API_ID", 0)
API_HASH = env("API_HASH")
SESSION = env("SESSION_STRING")
SOURCE_CHANNEL = env("SOURCE_CHANNEL", "@freebooksghar")
DEST_CHANNEL = env("DEST_CHANNEL") or env("CHANNEL_LINK")
CHANNEL_LINK = env("CHANNEL_LINK", "https://t.me/+-OhYRGyx6Kc3NzJl")
BYPASS_BOT = env("BYPASS_BOT", "@Nick_Bypass_Bot").lstrip("@")
FILES_BOT = env("FILES_BOT", "@omegaxfilesbot").lstrip("@")
SUFFIX = env("SUFFIX", "OmegaX")
FOOTER = env("FOOTER", "and by Team OmegaX")
DATA_DIR = Path(env("DATA_DIR", "/var/data"))
DB_PATH = env("DB_PATH", str(DATA_DIR / "omegax.db"))
SCAN_LIMIT = env_int("SCAN_LIMIT", 0)  # 0 = saare messages
MAX_LINKS = env_int("MAX_LINKS", 5)  # ek message me max links
WAIT_BYPASS = env_int("WAIT_BYPASS", 120)
WAIT_PDF = env_int("WAIT_PDF", 300)
WAIT_LINK = env_int("WAIT_LINK", 180)
UPLOAD_GAP = env_int("UPLOAD_GAP", 10)  # file-bot ko file bhejne ke beech seconds
SCAN_ONCE = env("SCAN_ONCE", "0") == "1"
START_OFFSET = env_int("START_OFFSET", 0)  # 0 = sabse naya message

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    level=logging.INFO,
    stream=sys.stdout,
    force=True,
)
log = logging.getLogger("omegax")


# ---------------------------------------------------------------- inbox
class Inbox:
    """Bots ke private replies ko queue me rakhta hai, taaki flow unka intezaar kar sake."""

    def __init__(self) -> None:
        self.queues: dict[str, asyncio.Queue] = {}

    def queue(self, key: str) -> asyncio.Queue:
        key = key.lower()
        if key not in self.queues:
            self.queues[key] = asyncio.Queue()
        return self.queues[key]

    async def push(self, key: str, message: Message) -> None:
        await self.queue(key).put(message)

    async def drain(self, key: str) -> None:
        q = self.queue(key)
        while not q.empty():
            q.get_nowait()

    async def wait(self, key: str, timeout: float) -> Message:
        return await asyncio.wait_for(self.queue(key).get(), timeout=timeout)


INBOX = Inbox()


async def inbox_handler(_client: Client, message: Message) -> None:
    user = getattr(message, "from_user", None)
    if not user:
        return
    key = (user.username or str(user.id)).lower()
    await INBOX.push(key, message)


# ---------------------------------------------------------------- helpers
async def click_button(message: Message, *keywords: str) -> bool:
    """Reply keyboard me matching button dabao."""
    markup = getattr(message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", None) if markup else None
    if not rows:
        return False
    for r, row in enumerate(rows):
        for c, button in enumerate(row):
            text = (getattr(button, "text", "") or "").lower()
            if any(k in text for k in keywords):
                try:
                    await message.click(c, r)
                    log.info("button dabaya: %s", text)
                    return True
                except RPCError as exc:
                    log.warning("button click fail: %s", exc)
                    return False
    return False


def buttons_links(message: Message) -> list[str]:
    markup = getattr(message, "reply_markup", None)
    rows = getattr(markup, "inline_keyboard", None) if markup else None
    out: list[str] = []
    for row in rows or []:
        for button in row:
            url = getattr(button, "url", None)
            if url and url not in out:
                out.append(url)
    return out


async def safe_send(client: Client, chat, text: str, **kwargs) -> Message | None:
    try:
        return await client.send_message(chat, text, **kwargs)
    except FloodWait as exc:
        log.warning("flood wait %ss", exc.value)
        await asyncio.sleep(exc.value + 2)
        return await client.send_message(chat, text, **kwargs)
    except RPCError as exc:
        log.error("send fail (%s): %s", chat, exc)
        return None


# ---------------------------------------------------------------- steps
async def resolve_bypass(client: Client, link: str) -> str:
    """Shortened link -> bypass bot -> direct/bypassed link."""
    await INBOX.drain(BYPASS_BOT)
    await safe_send(client, BYPASS_BOT, link)
    deadline = time.monotonic() + WAIT_BYPASS
    while time.monotonic() < deadline:
        try:
            msg = await INBOX.wait(BYPASS_BOT, timeout=max(5, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
        text = msg.text or msg.caption or ""
        if "bypass" in text.lower():
            data = parsing.parse_bypass_reply(text)
            if data["bypassed"]:
                log.info("bypass mila (%ss): %s", data["seconds"], data["bypassed"][:60])
                return data["bypassed"]
        if await click_button(msg, "web app", "bypass", "get link"):
            continue
    raise TimeoutError(f"bypass bot ne {WAIT_BYPASS}s me jawab nahi diya")


async def fetch_pdf(client: Client, bypass_url: str, work_dir: Path) -> Path:
    """Bypassed t.me/<bot>?start=... khol ke PDF download karo."""
    bot, param = parsing.parse_bot_start_link(bypass_url)
    if not bot:
        raise ValueError(f"bypassed link me bot start nahi mila: {bypass_url[:80]}")
    bot = bot.lstrip("@")
    await INBOX.drain(bot)
    await safe_send(client, bot, f"/start {param}")

    deadline = time.monotonic() + WAIT_PDF
    work_dir.mkdir(parents=True, exist_ok=True)
    while time.monotonic() < deadline:
        try:
            msg = await INBOX.wait(bot, timeout=max(5, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
        if msg.document or (msg.media and msg.document is None and msg.pdf):
            target = msg.document or msg
            name = getattr(target, "file_name", None) or "incoming.pdf"
            if not name.lower().endswith(".pdf"):
                name = Path(name).stem + ".pdf"
            path = work_dir / f"in-{uuid.uuid4().hex[:8]}-{parsing.clean_text(name)[:40]}"
            try:
                await msg.download(file_name=str(path))
                log.info("PDF mila: %s (%.1f KB)", path.name, path.stat().st_size / 1024)
                return path
            except RPCError as exc:
                log.warning("download fail: %s", exc)
        elif await click_button(msg, "get file", "download", "click here", "get pdf"):
            continue
    raise TimeoutError(f"{bot} ne {WAIT_PDF}s me PDF nahi bheja")


async def gen_link(client: Client, files: list[Path]) -> str:
    """File bot: /genlink -> files bhejo -> GENERATE LINK dabao -> link lo."""
    await INBOX.drain(FILES_BOT)
    await safe_send(client, FILES_BOT, "/genlink")
    await asyncio.sleep(3)
    for f in files:
        try:
            await client.send_document(FILES_BOT, str(f), force_document=True)
        except FloodWait as exc:
            await asyncio.sleep(exc.value + 2)
            await client.send_document(FILES_BOT, str(f), force_document=True)
        await asyncio.sleep(UPLOAD_GAP)

    deadline = time.monotonic() + WAIT_LINK
    clicked = False
    while time.monotonic() < deadline:
        try:
            msg = await INBOX.wait(FILES_BOT, timeout=max(5, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
        text = msg.text or msg.caption or ""
        link = parsing.parse_genlink_reply(text)
        if link:
            log.info("link bana: %s", link)
            return link
        if not clicked and await click_button(msg, "generate link", "generate"):
            clicked = True
            log.info("GENERATE LINK dabaya")
            await asyncio.sleep(3)
            continue
        if "pause" in text.lower():
            await click_button(msg, "resume", "start")
    raise TimeoutError(f"file bot ne {WAIT_LINK}s me link nahi diya")


def rename_pdf(src: Path, title: str) -> Path:
    name = parsing.safe_filename(title, SUFFIX)
    dest = src.with_name(name)
    n = 2
    while dest.exists() and dest != src:
        dest = src.with_name(parsing.safe_filename(f"{title} ({n})", SUFFIX))
        n += 1
    if dest != src:
        src.rename(dest)
    return dest


async def post_book(client: Client, title: str, link: str) -> None:
    caption = parsing.build_caption(title, CHANNEL_LINK, FOOTER)
    await safe_send(client, DEST_CHANNEL, caption)
    log.info("post ho gaya: %s -> %s", title[:50], link)


# ---------------------------------------------------------------- pipeline
async def process_message(client: Client, store: Store, msg: Message, work_dir: Path) -> None:
    chat_id = msg.chat.id
    text = msg.text or msg.caption or ""
    links = parsing.extract_links(text) + buttons_links(msg)

    info = brain.classify(text)
    if info.get("error"):
        log.warning("AI: %s", info["error"])
    if not info.get("is_book"):
        store.mark(chat_id, msg.id, "skipped", note="AI: book nahi")
        log.info("skip msg %s (book nahi)", msg.id)
        return

    title = info.get("book_name") or parsing.guess_book_name(text)
    if not title:
        store.mark(chat_id, msg.id, "skipped", note="naam nahi mila")
        return

    msg_links = info.get("links") or links
    msg_links = [l for l in msg_links if not l.startswith(CHANNEL_LINK)][:MAX_LINKS]
    if not msg_links:
        store.mark(chat_id, msg.id, "nolink", title=title)
        log.info("msg %s (%s): koi download link nahi", msg.id, title[:40])
        return

    pdfs: list[Path] = []
    try:
        for link in msg_links:
            bypass = await resolve_bypass(client, link)
            pdf = await fetch_pdf(client, bypass, work_dir)
            pdfs.append(pdf)
    except (TimeoutError, ValueError, RPCError) as exc:
        store.mark(chat_id, msg.id, "failed", title=title, note=str(exc)[:200])
        log.error("msg %s fail: %s", msg.id, exc)
        return

    if not pdfs:
        store.mark(chat_id, msg.id, "failed", title=title, note="pdf nahi mila")
        return

    named = []
    for i, pdf in enumerate(pdfs, start=1):
        part_title = title if len(pdfs) == 1 else f"{title} Part {i}"
        named.append(rename_pdf(pdf, part_title))

    try:
        link = await gen_link(client, named)
    except (TimeoutError, RPCError) as exc:
        store.mark(chat_id, msg.id, "failed", title=title, note=f"genlink: {exc}"[:200])
        log.error("genlink fail msg %s: %s", msg.id, exc)
        return

    await post_book(client, title, link)
    store.save_book(parsing.part_key(title), title, link, len(named))
    store.mark(chat_id, msg.id, "done", title=title, link=link)

    for pdf in named:  # disk saaf rakho
        try:
            pdf.unlink(missing_ok=True)
        except OSError:
            pass


async def scan(client: Client, store: Store) -> None:
    work_dir = DATA_DIR / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    done = 0
    async for msg in client.get_chat_history(SOURCE_CHANNEL, offset=START_OFFSET):
        if store.seen(msg.chat.id, msg.id):
            continue
        try:
            await process_message(client, store, msg, work_dir)
        except Exception as exc:  # noqa: BLE001 - ek msg fail ho to scan ruke nahi
            log.exception("msg %s par error", msg.id)
            store.mark(msg.chat.id, msg.id, "failed", note=f"{type(exc).__name__}: {exc}"[:200])
        done += 1
        if SCAN_LIMIT and done >= SCAN_LIMIT:
            log.info("SCAN_LIMIT %s pura", SCAN_LIMIT)
            break
        await asyncio.sleep(2)
    log.info("scan khatam: %s message dekhe | counts=%s", done, store.counts())


async def run() -> None:
    if not (API_ID and API_HASH and SESSION):
        print(
            "FATAL: API_ID, API_HASH aur SESSION_STRING set karo "
            "(my.telegram.org se api_id/api_hash, aur pyrogram se session string).",
            flush=True,
        )
        raise SystemExit(2)

    print(f"OmegaX pipeline v{VERSION} ({BUILD_STAMP}) booting…", flush=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    store = Store(DB_PATH)
    client = Client(
        "omegax",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=SESSION,
        workdir=str(DATA_DIR),
    )
    client.add_handler(MessageHandler(inbox_handler, filters.private))

    await client.start()
    me = await client.get_me()
    log.info("login: @%s (id %s)", me.username or me.first_name, me.id)

    try:
        chat = await client.get_chat(DEST_CHANNEL)
        log.info("destination: %s (%s)", getattr(chat, "title", ""), chat.id)
    except RPCError as exc:
        log.warning("destination resolve fail (%s) — join karne ki koshish", exc)
        try:
            chat = await client.join_chat(DEST_CHANNEL)
            log.info("destination join hua: %s (%s)", getattr(chat, "title", ""), chat.id)
        except RPCError as exc2:
            log.error("destination join bhi fail: %s", exc2)

    log.info("source: %s | bypass=%s | files=%s | suffix=.%s", SOURCE_CHANNEL, BYPASS_BOT, FILES_BOT, SUFFIX)
    await scan(client, store)
    store.close()

    if SCAN_ONCE:
        await client.stop()
        print("SCAN_ONCE=1 — kaam khatam, exit.", flush=True)
        return

    log.info("scan pura — naye messages ka intezaar (Ctrl+C se band)…")
    await asyncio.Event().wait()


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("band kiya gaya.", flush=True)
