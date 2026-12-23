"""SQLite state: kaun sa message ho gaya, kaun sa book, kaun sa link bana."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    chat_id   INTEGER NOT NULL,
    msg_id    INTEGER NOT NULL,
    status    TEXT NOT NULL,          -- done | skipped | failed | nolink
    title     TEXT DEFAULT '',
    link      TEXT DEFAULT '',
    note      TEXT DEFAULT '',
    ts        INTEGER NOT NULL,
    PRIMARY KEY (chat_id, msg_id)
);
CREATE TABLE IF NOT EXISTS books (
    part_key  TEXT PRIMARY KEY,       -- ek hi book ke parts ka common key
    title     TEXT NOT NULL,
    link      TEXT DEFAULT '',
    files     INTEGER DEFAULT 0,
    ts        INTEGER NOT NULL
);
"""


class Store:
    def __init__(self, path: str | Path = "omegax.db"):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(self.path)
        self.con.executescript(SCHEMA)
        self.con.commit()

    # ---------------- messages
    def seen(self, chat_id: int, msg_id: int) -> bool:
        cur = self.con.execute(
            "SELECT 1 FROM messages WHERE chat_id=? AND msg_id=?", (chat_id, msg_id)
        )
        return cur.fetchone() is not None

    def mark(self, chat_id: int, msg_id: int, status: str, title: str = "", link: str = "", note: str = "") -> None:
        self.con.execute(
            "INSERT OR REPLACE INTO messages (chat_id, msg_id, status, title, link, note, ts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (chat_id, msg_id, status, title, link, note, int(time.time())),
        )
        self.con.commit()

    def counts(self) -> dict:
        rows = self.con.execute("SELECT status, COUNT(*) FROM messages GROUP BY status").fetchall()
        return dict(rows)

    # ---------------- books
    def book_link(self, part_key: str) -> str:
        cur = self.con.execute("SELECT link FROM books WHERE part_key=?", (part_key,))
        row = cur.fetchone()
        return row[0] if row else ""

    def save_book(self, part_key: str, title: str, link: str, files: int) -> None:
        self.con.execute(
            "INSERT INTO books (part_key, title, link, files, ts) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(part_key) DO UPDATE SET title=excluded.title, link=excluded.link, "
            "files=excluded.files, ts=excluded.ts",
            (part_key, title, link, files, int(time.time())),
        )
        self.con.commit()

    def close(self) -> None:
        self.con.close()
