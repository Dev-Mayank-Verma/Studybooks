"""Seedha link se PDF laao: Google Drive, ya koi bhi direct .pdf URL (bina bypass bot)."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import requests

log = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF"
DRIVE_BASE = os.getenv("DRIVE_BASE", "https://drive.google.com").rstrip("/")
_CONFIRM_RE = re.compile(r"confirm=([0-9A-Za-z_-]+)")
_UUID_RE = re.compile(r"uuid=([0-9A-Za-z_-]+)")
_CD_RE = re.compile(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)\"?", re.I)
_DRIVE_ID_RE = re.compile(r"(?:drive|docs)\.google\.com/(?:file/d/|open\?[^#\s]*?id=|uc\?[^#\s]*?id=)([\w-]{10,})", re.I)

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "*/*"})
    return s


def is_direct_link(url: str) -> bool:
    """Bypass bot ki zaroorat nahi: Drive file ya seedha pdf URL."""
    low = (url or "").lower()
    if "drive.google.com" in low or "docs.google.com" in low or "drive.usercontent.google.com" in low:
        return True
    return urlparse(low).path.endswith(".pdf")


def drive_file_id(url: str) -> str:
    """drive.google.com ka id; DRIVE_BASE kisi proxy par ho to /uc aur /open bhi."""
    m = _DRIVE_ID_RE.search(url or "")
    if m:
        return m.group(1)
    parsed = urlparse(url or "")
    base_host = urlparse(DRIVE_BASE).netloc.lower()
    if base_host and parsed.netloc.lower() == base_host and parsed.path in ("/uc", "/open"):
        ids = parse_qs(parsed.query).get("id") or []
        if ids and len(ids[0]) >= 10:
            return ids[0]
    return ""


def _name_from_headers(headers) -> str:
    m = _CD_RE.search(headers.get("content-disposition") or "")
    return unquote(m.group(1).strip()) if m else ""


def _stream(resp, dest: Path, max_mb: int) -> int:
    limit = max_mb * 1024 * 1024
    written = 0
    with dest.open("wb") as fh:
        for chunk in resp.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            written += len(chunk)
            if written > limit:
                raise ValueError(f"file {max_mb} MB se badi hai")
            fh.write(chunk)
    return written


def _check_pdf(path: Path) -> None:
    with path.open("rb") as fh:
        head = fh.read(4)
    if head != PDF_MAGIC:
        path.unlink(missing_ok=True)
        raise ValueError("file PDF format me nahi hai")


def download_drive(session: requests.Session, file_id: str, dest: Path, max_mb: int, timeout: int) -> tuple[Path, str]:
    url = f"{DRIVE_BASE}/uc?export=download&id={file_id}"
    r = session.get(url, stream=True, timeout=timeout, allow_redirects=True)
    try:
        r.raise_for_status()
        ctype = (r.headers.get("content-type") or "").lower()
        name = _name_from_headers(r.headers)
        if "html" in ctype or "text/" in ctype:
            body = r.text[:400000]
            confirm = _CONFIRM_RE.search(body)
            if not confirm:
                if "quota" in body.lower():
                    raise ValueError("Drive quota limit — thodi der baad try karo")
                raise ValueError("Drive ne PDF nahi diya (file private hai ya permission 'Anyone with the link' nahi hai)")
            retry = f"{url}&confirm={confirm.group(1)}"
            uuid = _UUID_RE.search(body)
            if uuid:
                retry += f"&uuid={uuid.group(1)}"
            r.close()
            r = session.get(retry, stream=True, timeout=timeout, allow_redirects=True)
            r.raise_for_status()
            ctype = (r.headers.get("content-type") or "").lower()
            name = _name_from_headers(r.headers) or name
            if "html" in ctype or "text/" in ctype:
                raise ValueError("Drive ne confirm ke baad bhi PDF nahi diya")
        _stream(r, dest, max_mb)
    finally:
        r.close()
    _check_pdf(dest)
    return dest, name


def download_url(session: requests.Session, url: str, dest: Path, max_mb: int = 50, timeout: int = 90) -> tuple[Path, str]:
    """Drive ya direct PDF URL se file laao. (path, header se naam)."""
    fid = drive_file_id(url)
    if fid:
        return download_drive(session, fid, dest, max_mb, timeout)
    r = session.get(url, stream=True, timeout=timeout, allow_redirects=True)
    try:
        r.raise_for_status()
        ctype = (r.headers.get("content-type") or "").lower()
        if "html" in ctype:
            raise ValueError("link PDF nahi hai (HTML page mila)")
        name = _name_from_headers(r.headers)
        _stream(r, dest, max_mb)
    finally:
        r.close()
    _check_pdf(dest)
    return dest, name
