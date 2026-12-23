"""Pure parsing helpers — koi network nahi, isliye test karna aasan."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from urllib.parse import parse_qs, urlparse

URL_RE = re.compile(r"https?://[^\s<>\"'()]+", re.I)
TG_START_RE = re.compile(r"(?:https?://)?t(?:elegram)?\.me/([A-Za-z0-9_]{4,})\?start=([A-Za-z0-9_\-]+)", re.I)

# caption me aane wale kachre
_EMOJI = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]")
_WS = re.compile(r"\s+")
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


def extract_links(*texts: str) -> list[str]:
    """Text (aur caption) me se saare links, order bachake, duplicate hata ke."""
    out: list[str] = []
    for text in texts:
        if not text:
            continue
        for m in URL_RE.finditer(text):
            link = m.group(0).rstrip(".,)")
            if link not in out:
                out.append(link)
    return out


_TUTORIAL = ("youtube.com", "youtu.be", "instagram.com", "facebook.com", "whatsapp.com", "play.google.com")


def is_tutorial_link(url: str) -> bool:
    """Tutorial / social / app-store links — download nahi maane jaate."""
    low = (url or "").lower()
    return any(host in low for host in _TUTORIAL)


def parse_post_link(url: str) -> tuple[str, int]:
    """t.me/<channel>/<msg_id> ya t.me/c/<internal_id>/<msg_id> -> (chat ref, msg id)."""
    url = (url or "").strip()
    m = re.search(r"t\.me/c/(\d+)/(\d+)", url, re.I)
    if m:
        return f"-100{m.group(1)}", int(m.group(2))
    m = re.search(r"t\.me/([A-Za-z0-9_]{4,})/(\d+)", url, re.I)
    if m:
        return m.group(1), int(m.group(2))
    return "", 0


def parse_bypass_reply(text: str) -> dict:
    """@Nick_Bypass_Bot ke reply me se original + bypassed link nikalo."""
    text = text or ""
    bypassed = ""
    m = re.search(r"bypass(?:ed)?\s*link\s*[:\-]?\s*\n?\s*✅?\s*(https?://\S+)", text, re.I)
    if m:
        bypassed = m.group(1).strip()
    if not bypassed:
        # aakhri t.me link aksar bypassed hota hai
        tg = [u for u in extract_links(text) if "t.me/" in u]
        bypassed = tg[-1] if tg else ""

    original = ""
    m = re.search(r"original\s*link\s*[:\-]?\s*\n?\s*✅?\s*(https?://\S+)", text, re.I)
    if m:
        original = m.group(1).strip()

    secs = 0
    m = re.search(r"time\s*taken\s*[:\-]?\s*(\d+)", text, re.I)
    if m:
        secs = int(m.group(1))
    return {"original": original, "bypassed": bypassed, "seconds": secs}


def parse_genlink_reply(text: str) -> str:
    """File-bot ke reply me se generated link."""
    for link in extract_links(text or ""):
        if "?start=" in link:
            return link
    return ""


def parse_bot_start_link(url: str) -> tuple[str, str]:
    """t.me/somebot?start=PARAM -> ('somebot', 'PARAM')."""
    m = TG_START_RE.search(url or "")
    if m:
        return m.group(1), m.group(2)
    parsed = urlparse(url or "")
    if "t.me" in parsed.netloc:
        qs = parse_qs(parsed.query)
        if qs.get("start"):
            return parsed.path.strip("/"), qs["start"][0]
    return "", ""


def clean_text(text: str) -> str:
    """Fancy unicode fonts (𝗖𝗟𝗔𝗦𝗦 -> CLASS), emoji aur extra spaces hata do."""
    text = unicodedata.normalize("NFKC", text or "")
    text = _EMOJI.sub(" ", text)
    text = text.replace("\u200b", " ")
    return _WS.sub(" ", text).strip()


def guess_book_name(text: str) -> str:
    """AI fail ho jaye to caption se sabse sambhavit book naam (fallback)."""
    lines = [clean_text(l) for l in (text or "").splitlines()]
    lines = [l for l in lines if len(l) >= 4]
    best = ""
    for line in lines:
        low = line.lower()
        if any(k in low for k in ("click", "download", "share", "tutorial", "watch", "join", "free")):
            continue
        if "http" in low:
            continue
        if any(k in low for k in ("class", "book", "pdf", "chapter", "part", "edition", "neet", "jee", "cbse")):
            return line[:90]
        if not best and len(line) > 6:
            best = line
    return best[:90]


def safe_filename(name: str, suffix: str = "OmegaX", max_len: int = 80) -> str:
    """'OSWA@L CBSE Class 10th TEXTBOOK PLUS' -> 'OSWA@L CBSE Class 10th TEXTBOOK PLUS.OmegaX.pdf'."""
    name = clean_text(name or "")
    name = _BAD_CHARS.sub(" ", name)
    name = _WS.sub(" ", name).strip(" .-_")
    if name.lower().endswith(".pdf"):
        name = name[:-4].strip(" .-_")
    suffix = _BAD_CHARS.sub("", (suffix or "").strip()).strip(" .-_")
    if suffix and not name.lower().endswith("." + suffix.lower()):
        name = f"{name}.{suffix}" if name else suffix
    if not name:
        name = "book"
    if len(name) > max_len:
        name = name[:max_len].rsplit(" ", 1)[0].strip(" .-_")
    return f"{name}.pdf"


def build_caption(title: str, channel_link: str, footer: str = "and by Team OmegaX") -> str:
    """Final post ka caption: PDF ka naam + footer + channel link."""
    name = title.strip()
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    parts = [name]
    if footer:
        parts.append(footer)
    if channel_link:
        parts.append(channel_link)
    return "\n\n".join(parts)[:1000]


def part_key(title: str) -> str:
    """Ek hi book ke parts ka common key: 'X Part 2' -> 'x'."""
    low = clean_text(title).lower()
    low = re.sub(r"\b(part|volume|vol|chapter|ch|book)\s*[-–]?\s*\d+\b", " ", low)
    low = re.sub(r"\b\d+\b", " ", low)
    low = re.sub(r"[^a-z0-9\u0900-\u097F ]+", " ", low)
    return _WS.sub(" ", low).strip()
