# OmegaX pipeline (v1.0.0)

Ek hi worker jo pura chain chalata hai:

```
@freebooksghar ke purane messages
        |  (Pyrogram user session)
        v
AI (Sarvam) — book hai ya nahi, book ka naam, class/subject, download links
        |
        v
@Nick_Bypass_Bot  ->  bypassed link (t.me/<bot>?start=...)
        |
        v
woh bot khol ke PDF download  (Pyrogram)
        |
        v
naam badla: "<Book Name>.OmegaX.pdf"
        |
        v
@omegaxfilesbot  -> /genlink -> files -> "GENERATE LINK" -> naya link
        |
        v
destination channel (-1005946620071) me post:
    <Book Name>.pdf
    and by Team OmegaX
    https://t.me/+-OhYRGyx6Kc3NzJl
```

Ek message me ek se zyada link hon to **saare PDF ek hi file-bot link me** jaate hain, aur ek hi post hoti hai.

## Zaroori (env vars)

| Env | Matlab |
|---|---|
| `API_ID`, `API_HASH` | my.telegram.org → API development tools |
| `SESSION_STRING` | Pyrogram string session (chat me kabhi nahi, sirf env me) |
| `AI_KEY` | Sarvam API key (`sk_...`) |
| `SOURCE_CHANNEL` | default `@freebooksghar` |
| `DEST_CHANNEL` | `-1005946620071` (ya invite link) |
| `CHANNEL_LINK` | post ke neeche lagne wala channel link |
| `BYPASS_BOT` | `@Nick_Bypass_Bot` |
| `FILES_BOT` | `@omegaxfilesbot` |
| `SUFFIX` | `OmegaX` → `book.OmegaX.pdf` |
| `SCAN_LIMIT` | 0 = saare messages, 10 = pehle 10 |
| `WAIT_BYPASS` / `WAIT_PDF` / `WAIT_LINK` | har step ka timeout (seconds) |
| `UPLOAD_GAP` | file-bot ko do files ke beech seconds |

## Session string banana (ek baar, apne computer par)

```bash
pip install pyrogram
python - <<'PY'
from pyrogram import Client
with Client("session_gen", api_id=API_ID, api_hash="API_HASH") as app:
    print(app.export_session_string())
PY
```

Phone number + OTP maangega. Jo string print ho woh `SESSION_STRING` me daalo — **kisi chat me nahi**.

## Render par deploy

1. Render → **New → Background Worker** (web service nahi, port ki zaroorat nahi).
2. Repo connect karo (ya `Dockerfile` ke bina: Build `pip install -r requirements.txt`, Start `python worker.py`).
3. **Disk** add karo: mount path `/var/data`, 1–5 GB (session, sqlite, temp PDFs).
4. Env vars daalo (`.env.example` dekho).
5. Deploy. Log me `login: @username`, `destination: …`, phir `scan khatam` dikhega.

Pehla run test karne ke liye `SCAN_LIMIT=2` rakho — 2 message process honge, phir `SCAN_ONCE=1` se process exit ho jayega.

## Tests (offline, token ki zaroorat nahi)

```bash
python tests/test_parsing.py   # bypass/genlink parse, filename, caption, part key — 14/14
python tests/test_flow.py      # nakli Pyrogram client se pura flow — 15/15
```

## Dhyan rakhne wali baatein

- **Ye user account automation hai** — Telegram ke rules ke against, account restrict ho sakta hai. Risk aapka.
- `bypass bot` aur file bot ke reply ke format badle to `parsing.py` me regex badalna padega.
- Har book ka PDF temp me `/var/data/work` me aata hai aur post ke baad delete ho jata hai.
- sqlite (`omegax.db`) yaad rakhta hai kaun sa message ho gaya — dobara run karne par duplicate post nahi hogi.
- Books paid/copyrighted hain to unko re-distribute karna aapki zimmedari hai.

## Files

```
worker.py    Pyrogram client, scan, bypass, download, genlink, post
brain.py     Sarvam AI — book detect + naam + links
parsing.py   bypass/genlink parse, filename, caption, part key (pure functions)
db.py        sqlite state
tests/       offline tests (2)
```
