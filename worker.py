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
from pyrogram.handlers import EditedMessageHandler, MessageHandler
from pyrogram.types import Message

import brain
import downloads
import parsing
from db import Store

VERSION = "1.1.7"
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
WAIT_BYPASS = env_int("WAIT_BYPASS", 600)
WAIT_PDF = env_int("WAIT_PDF", 300)
WAIT_LINK = env_int("WAIT_LINK", 180)
UPLOAD_GAP = env_int("UPLOAD_GAP", 10)  # file-bot ko file bhejne ke beech seconds
SCAN_ONCE = env("SCAN_ONCE", "0") == "1"
DEBUG_BOTS = env("DEBUG_BOTS", "0") == "1"  # 1 = bots se aane wale har message ka detail log
TRUST_LINKS = env("TRUST_LINKS", "1") == "1"  # AI book na bole par link ho to bhi try karo
DRY_RUN = env("DRY_RUN", "0") == "1"  # 1 = sirf log karo, koi bot/download nahi
MAX_MB = env_int("MAX_MB", 50)
# Seedha link(s) — Drive ya direct PDF. Set ho to caption ke link ki jagah yahi use hoga
# (bypass bot skip). Ek se zyada ho to comma se alag karo.
DIRECT_LINK = [u.strip() for u in env("DIRECT_LINK").split(",") if u.strip()]
# TG post ka link (jisme "CLICK HERE" chhupa hyperlink hai) — sirf wahi post process karo
POST_LINKS = [u.strip() for u in env("POST_LINK").split(",") if u.strip()]
START_OFFSET = env_int("START_OFFSET", 0)  # 0 = sabse naya message

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    level=logging.INFO,
    stream=sys.stdout,
    force=True,
)
log = logging.getLogger("omegax")

DEST_PEER: int | str = 0  # join ke baad resolved chat id yahan aata hai


def writable_dir(path: Path) -> Path | None:
    """Folder banake likh ke dekho; na ho to None (disk attach nahi hua ho sakta)."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("ok", "utf-8")
        probe.unlink()
        return path
    except OSError:
        return None


def resolve_data_dir() -> Path:
    good = writable_dir(DATA_DIR)
    if good:
        return good
    fallback = writable_dir(Path.cwd() / "data")
    log.error(
        "DATA_DIR %s par likhne ki permission nahi (Render par disk attach/mount path check karo) — "
        "fallback %s (ye data deploy ke baad nahi bachega)",
        DATA_DIR,
        fallback,
    )
    return fallback or Path.cwd()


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
    if DEBUG_BOTS:
        buttons = [
            (getattr(b, "text", "") or "")
            for row in getattr(getattr(message, "reply_markup", None), "inline_keyboard", None) or []
            for b in row
        ]
        log.info(
            "IN[%s] doc=%s text=%r buttons=%s",
            key,
            bool(getattr(message, "document", None)),
            ((message.text or message.caption or "")[:120]),
            buttons,
        )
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


def entity_links(message: Message) -> list[str]:
    """Caption/text me chhupe hyperlink ("CLICK HERE") — msg.entities me url hota hai."""
    out: list[str] = []
    for attr in ("entities", "caption_entities"):
        for entity in getattr(message, attr, None) or []:
            url = getattr(entity, "url", None)
            if url and url not in out:
                out.append(url)
    return out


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
async def recent_messages(client: Client, chat, limit: int = 6) -> list:
    """Bot ke chat ki latest messages — update handler par depend nahi (fallback)."""
    try:
        return [m async for m in client.get_chat_history(chat, limit=limit)]
    except RPCError as exc:
        log.warning("history fetch fail %s: %s", chat, exc)
        return []
    except Exception as exc:  # noqa: BLE001 - polling fallback kabhi flow na roke
        log.debug("history poll skip (%s): %s", chat, exc)
        return []


async def resolve_bypass(client: Client, link: str) -> str:
    """Shortened link -> bypass bot -> bypassed link (processing msg ignore, web-app button skip)."""
    await INBOX.drain(BYPASS_BOT)
    await safe_send(client, BYPASS_BOT, link)
    started = time.monotonic()
    deadline = started + WAIT_BYPASS
    resend_after = started + min(420, WAIT_BYPASS * 0.7)
    last_note = started
    while time.monotonic() < deadline:
        # 1) chat history poll (updates miss ho jayein to bhi kaam kare)
        for old_msg in await recent_messages(client, BYPASS_BOT):
            text = old_msg.text or old_msg.caption or ""
            if "bypass" in text.lower():
                data = parsing.parse_bypass_reply(text)
                if data["bypassed"]:
                    log.info("bypass mila history se (%ss): %s", data["seconds"], data["bypassed"][:70])
                    return data["bypassed"]
        if resend_after and time.monotonic() > resend_after:
            log.warning("bypass reply nahi aaya — link dobara bhej rahe hain")
            await safe_send(client, BYPASS_BOT, link)
            resend_after = 0
        if time.monotonic() - last_note > 60:
            log.info("bypass ka intezaar… %ds ho gaye", int(time.monotonic() - started))
            last_note = time.monotonic()
        await asyncio.sleep(3)
        try:
            msg = await INBOX.wait(BYPASS_BOT, timeout=max(5, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
        text = msg.text or msg.caption or ""
        blinks = buttons_links(msg)
        btexts = [
            (getattr(b, "text", "") or "")
            for row in getattr(getattr(msg, "reply_markup", None), "inline_keyboard", None) or []
            for b in row
        ]
        log.info(
            "bypass reply: text=%r photo=%s doc=%s buttons=%s btn_links=%s",
            text[:140],
            bool(getattr(msg, "photo", None)),
            bool(getattr(msg, "document", None)),
            btexts,
            [l[:60] for l in blinks],
        )
        if not text and blinks:
            # bot ne link button me diya
            tg = [l for l in blinks if "t.me/" in l]
            if tg:
                log.info("bypass link button se mila: %s", tg[0][:80])
                return tg[0]
        if "bypass" in text.lower():
            data = parsing.parse_bypass_reply(text)
            if data["bypassed"]:
                log.info("bypass mila (%ss): %s", data["seconds"], data["bypassed"][:60])
                return data["bypassed"]
        # "Web App" / "Share" button jaan-boojh kar skip — woh link nahi deta
        if await click_button(msg, "get bypass link", "bypass link", "get link"):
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
    seen_names: set[str] = set()
    while time.monotonic() < deadline:
        for old_msg in await recent_messages(client, bot, 5):
            doc = getattr(old_msg, "document", None)
            if doc and getattr(doc, "file_name", "") not in seen_names:
                seen_names.add(doc.file_name or "")
                name = doc.file_name or "incoming.pdf"
                if not name.lower().endswith(".pdf"):
                    name = Path(name).stem + ".pdf"
                path = work_dir / f"in-{uuid.uuid4().hex[:8]}-{parsing.clean_text(name)[:40]}"
                try:
                    await old_msg.download(file_name=str(path))
                    log.info("PDF mila (history se): %s (%.1f KB)", path.name, path.stat().st_size / 1024)
                    return path
                except RPCError as exc:
                    log.warning("download fail: %s", exc)
        try:
            msg = await INBOX.wait(bot, timeout=max(5, deadline - time.monotonic()))
        except asyncio.TimeoutError:
            break
        log.info(
            "bot reply: doc=%s text=%r",
            bool(getattr(msg, "document", None)),
            ((msg.text or msg.caption or "")[:100]),
        )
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
        elif await click_button(
            msg, "get file", "download", "click here", "get pdf", "join", "subscribe", "verify", "continue"
        ):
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


async def post_book(client: Client, title: str, link: str) -> bool:
    """Destination me post; PEER_ID_INVALID aaye to invite link se join karke dobara."""
    global DEST_PEER
    caption = parsing.build_caption(title, CHANNEL_LINK, FOOTER)
    for attempt in (1, 2):
        target = DEST_PEER or DEST_CHANNEL
        try:
            await client.send_message(target, caption)
            log.info("post ho gaya: %s -> %s", title[:50], link)
            return True
        except FloodWait as exc:
            log.warning("flood wait %ss", exc.value)
            await asyncio.sleep(exc.value + 2)
        except RPCError as exc:
            log.warning("post fail (try %s, target=%s): %s", attempt, target, exc)
            if attempt == 2:
                break
            try:
                chat = await client.join_chat(CHANNEL_LINK or DEST_CHANNEL)
                DEST_PEER = chat_id_of(chat) or await resolve_dest(client)
                log.info("destination join hua: %s (%s)", getattr(chat, "title", ""), DEST_PEER)
            except RPCError as exc2:
                log.error("destination join fail: %s", exc2)
                break
    log.error("post nahi hua: %s", title[:60])
    return False


# ---------------------------------------------------------------- pipeline
async def process_message(client: Client, store: Store, msg: Message, work_dir: Path) -> None:
    chat_id = msg.chat.id
    text = msg.text or msg.caption or ""
    links: list[str] = []
    for link in parsing.extract_links(text) + entity_links(msg) + buttons_links(msg):
        if link in links or link.rstrip("/") == CHANNEL_LINK.rstrip("/"):
            continue
        if parsing.is_tutorial_link(link):
            continue
        links.append(link)

    info = brain.classify(text)
    ai_failed = bool(info.get("error"))
    if ai_failed:
        log.warning("AI: %s — heuristic se try kar rahe hain", info["error"])
        guess = parsing.guess_book_name(text)
        if guess and links:
            info = {
                "is_book": True,
                "book_name": guess,
                "class_level": "",
                "subject": "",
                "links": links,
                "error": info["error"],
            }
    if not info.get("is_book"):
        # AI "book nahi" bole par message me asli download link + naam ho to bhi book maano
        guess = parsing.guess_book_name(text)
        real_links = [l for l in links if "t.me/" not in l.lower()]
        if guess and real_links and TRUST_LINKS:
            log.info("AI ne book nahi kaha, par link+naam hai — process kar rahe hain: %s", guess[:50])
            info = {
                "is_book": True,
                "book_name": guess,
                "class_level": "",
                "subject": "",
                "links": real_links,
                "error": "",
            }
        else:
            store.mark(chat_id, msg.id, "skipped", note="book nahi" + (" (AI fail)" if ai_failed else ""))
            log.info("skip msg %s (book nahi): %s", msg.id, parsing.clean_text(text)[:70])
            return

    title = info.get("book_name") or parsing.guess_book_name(text)
    if not title:
        store.mark(chat_id, msg.id, "skipped", note="naam nahi mila")
        return

    if DIRECT_LINK:
        log.info("DIRECT_LINK use ho raha hai (%s link) — bypass bot skip", len(DIRECT_LINK))
        msg_links = list(DIRECT_LINK)[:MAX_LINKS]
    else:
        msg_links = []
    for link in ([] if DIRECT_LINK else (info.get("links") or []) + links):
        if link in msg_links or link.rstrip("/") == CHANNEL_LINK.rstrip("/"):
            continue
        if parsing.is_tutorial_link(link):
            continue
        msg_links.append(link)
    msg_links = msg_links[:MAX_LINKS]
    if not msg_links:
        store.mark(chat_id, msg.id, "nolink", title=title)
        log.info("msg %s (%s): koi download link nahi", msg.id, title[:40])
        return

    if DRY_RUN:
        log.info(
            "DRY msg %s | book=%r | class=%r | links=%s",
            msg.id,
            title[:60],
            info.get("class_level", ""),
            msg_links,
        )
        store.mark(chat_id, msg.id, "dry", title=title, note=", ".join(msg_links)[:200])
        return

    pdfs: list[Path] = []
    session = downloads.make_session()
    try:
        for link in msg_links:
            if downloads.is_direct_link(link):
                dest = work_dir / f"dl-{uuid.uuid4().hex[:8]}.pdf"
                log.info("seedha download: %s", link[:80])
                pdf, header_name = await asyncio.to_thread(
                    downloads.download_url, session, link, dest, MAX_MB
                )
                pdfs.append(pdf)
                if header_name:
                    log.info("Drive/HTTP naam: %s", header_name[:60])
            else:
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

    posted = await post_book(client, title, link)
    store.save_book(parsing.part_key(title), title, link, len(named))
    store.mark(
        chat_id,
        msg.id,
        "done" if posted else "failed",
        title=title,
        link=link,
        note="" if posted else "post fail (channel resolve)",
    )

    for pdf in named:  # disk saaf rakho
        try:
            pdf.unlink(missing_ok=True)
        except OSError:
            pass


async def process_post_links(client: Client, store: Store, data_dir: Path) -> None:
    """POST_LINK wale messages sirf process karo (pura channel scan nahi)."""
    work_dir = data_dir / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    for link in POST_LINKS:
        ref, msg_id = parsing.parse_post_link(link)
        if not ref:
            log.error("POST_LINK samajh nahi aaya: %s", link)
            continue
        try:
            msg = await client.get_messages(ref, msg_id)
        except RPCError as exc:
            log.error("message %s/%s fetch fail: %s", ref, msg_id, exc)
            continue
        if not msg or getattr(msg, "empty", False):
            log.error("message %s/%s khali mila", ref, msg_id)
            continue
        log.info("POST_LINK se message mila: %s/%s", ref, msg_id)
        await process_message(client, store, msg, work_dir)


async def scan(client: Client, store: Store, data_dir: Path) -> None:
    work_dir = data_dir / "work"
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


def silence_peer_noise() -> None:
    """asyncio ke 'Peer id invalid' traceback ko chup karo — updates drop NAHI karte."""
    logging.getLogger("asyncio").setLevel(logging.CRITICAL)
    log.info("peer-noise: asyncio logger chup, updates poore process honge")


def chat_id_of(chat) -> int:
    """Chat / ChatPreview / invite-link preview se id nikalo (preview me .id nahi hota)."""
    for attr in ("id", "chat_id"):
        value = getattr(chat, attr, None)
        if isinstance(value, int):
            return value
    inner = getattr(chat, "chat", None)
    if inner is not None:
        value = getattr(inner, "id", None)
        if isinstance(value, int):
            return value
    return 0


async def resolve_dest(client: Client) -> int:
    """Destination ka asli id; invite link se join karke bhi try karta hai."""
    for candidate in (DEST_CHANNEL, CHANNEL_LINK):
        if not candidate:
            continue
        try:
            chat = await client.get_chat(candidate)
            cid = chat_id_of(chat)
            if cid:
                log.info("destination: %s (%s)", getattr(chat, "title", ""), cid)
                return cid
            log.warning("destination preview mila (%s) — join try kar rahe hain", type(chat).__name__)
        except RPCError as exc:
            log.warning("resolve fail %s (%s)", candidate, exc)
        try:
            joined = await client.join_chat(candidate)
            cid = chat_id_of(joined)
            if not cid:
                try:
                    cid = chat_id_of(await client.get_chat(candidate))
                except RPCError as exc:
                    log.warning("join ke baad get_chat fail: %s", exc)
            if cid:
                log.info("destination join hua: %s (%s)", getattr(joined, "title", ""), cid)
                return cid
            log.error("join hua par id nahi mili (%s)", type(joined).__name__)
        except RPCError as exc:
            log.error("join fail %s: %s", candidate, exc)
    return 0


async def run() -> None:
    if not (API_ID and API_HASH and SESSION):
        print(
            "FATAL: API_ID, API_HASH aur SESSION_STRING set karo "
            "(my.telegram.org se api_id/api_hash, aur pyrogram se session string).",
            flush=True,
        )
        raise SystemExit(2)

    print(f"OmegaX pipeline v{VERSION} ({BUILD_STAMP}) booting…", flush=True)
    silence_peer_noise()
    data_dir = resolve_data_dir()
    log.info("data dir: %s", data_dir)
    db_path = Path(DB_PATH)
    if writable_dir(db_path.parent) is None:
        db_path = data_dir / "omegax.db"
        log.warning("DB_PATH %s likhne layak nahi — %s use kar rahe hain", DB_PATH, db_path)
    store = Store(db_path)
    client = Client(
        "omegax",
        api_id=API_ID,
        api_hash=API_HASH,
        session_string=SESSION,
        workdir=str(data_dir),
    )
    client.add_handler(MessageHandler(inbox_handler, filters.private))
    client.add_handler(EditedMessageHandler(inbox_handler, filters.private))

    await client.start()
    me = await client.get_me()
    log.info("login: @%s (id %s)", me.username or me.first_name, me.id)

    # Pyrogram ko known peers chahiye; warna update par "Peer id invalid" spam aata hai
    try:
        dialogs = 0
        async for _ in client.get_dialogs(limit=300):
            dialogs += 1
        log.info("dialogs cache: %s", dialogs)
    except RPCError as exc:
        log.warning("dialogs cache fail: %s", exc)

    global DEST_PEER
    DEST_PEER = await resolve_dest(client)
    if not DEST_PEER:
        log.error(
            "destination resolve nahi hua — DEST_CHANNEL me invite link daalo "
            "(jaise https://t.me/+-OhYRGyx6Kc3NzJl) aur account us channel ka member ho"
        )

    log.info("source: %s | bypass=%s | files=%s | suffix=.%s", SOURCE_CHANNEL, BYPASS_BOT, FILES_BOT, SUFFIX)
    if POST_LINKS:
        log.info("POST_LINK mode: %s post (pura scan nahi)", len(POST_LINKS))
        await process_post_links(client, store, data_dir)
    else:
        await scan(client, store, data_dir)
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
