"""Oddiy SQLite ombori: g'oyalar, videolar navbati, sozlamalar, statistika."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    hook TEXT,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS videos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic TEXT NOT NULL,
    title TEXT,
    description TEXT,
    tags TEXT,
    path TEXT,
    -- draft: tayyor, tasdiq kutmoqda; queued: yuklash navbatida;
    -- uploaded: YouTube'da; failed: xato; deleted: bekor qilingan
    status TEXT NOT NULL DEFAULT 'draft',
    youtube_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    uploaded_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    taken_at TEXT NOT NULL,
    subscribers INTEGER,
    views INTEGER,
    videos INTEGER
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # --- settings ---
    def get(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )
        self.conn.commit()

    # --- ideas ---
    def add_ideas(self, ideas: list[dict]) -> list[int]:
        ids = []
        for idea in ideas:
            cur = self.conn.execute(
                "INSERT INTO ideas(topic, hook, created_at) VALUES(?, ?, ?)",
                (idea["topic"], idea.get("hook", ""), _now()),
            )
            ids.append(cur.lastrowid)
        self.conn.commit()
        return ids

    def idea(self, idea_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM ideas WHERE id=?", (idea_id,)).fetchone()

    def next_unused_idea(self) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM ideas WHERE used=0 ORDER BY id LIMIT 1"
        ).fetchone()

    def mark_idea_used(self, idea_id: int) -> None:
        self.conn.execute("UPDATE ideas SET used=1 WHERE id=?", (idea_id,))
        self.conn.commit()

    def recent_topics(self, limit: int = 80) -> list[str]:
        """Eng yangi mavzular (videolar nomi bilan) birinchi: takrorlamaslik uchun."""
        vids = self.conn.execute(
            "SELECT topic, title FROM videos WHERE topic!='COMPILATION' ORDER BY id DESC"
        ).fetchall()
        ideas = self.conn.execute("SELECT topic FROM ideas ORDER BY id DESC").fetchall()
        out: list[str] = []
        for r in vids:
            title = (r["title"] or "").split("|")[0].strip()
            out.append(f"{r['topic']} ({title})" if title else r["topic"])
        out += [r["topic"] for r in ideas]
        seen: set[str] = set()
        return [t for t in out if not (t in seen or seen.add(t))][:limit]

    def past_lessons(self) -> list[str]:
        """Bekor qilinmagan videolar: 'mavzu (nom)' ko'rinishida."""
        rows = self.conn.execute(
            "SELECT topic, title FROM videos WHERE status!='deleted' AND topic!='COMPILATION' "
            "ORDER BY id DESC"
        ).fetchall()
        return [f"{r['topic']} ({(r['title'] or '').split('|')[0].strip()})" for r in rows]

    def past_titles(self) -> list[str]:
        """Bekor qilinmagan videolar nomlari (takrorni aniqlash uchun)."""
        rows = self.conn.execute(
            "SELECT title FROM videos WHERE status!='deleted' AND topic!='COMPILATION' "
            "AND title IS NOT NULL"
        ).fetchall()
        return [r["title"] for r in rows]

    # --- videos ---
    def add_video(self, topic: str, meta: dict, path: str, status: str = "draft") -> int:
        cur = self.conn.execute(
            "INSERT INTO videos(topic, title, description, tags, path, status, created_at) "
            "VALUES(?, ?, ?, ?, ?, ?, ?)",
            (
                topic,
                meta["title"],
                meta["description"],
                json.dumps(meta.get("tags", []), ensure_ascii=False),
                path,
                status,
                _now(),
            ),
        )
        self.conn.commit()
        return cur.lastrowid

    def video(self, video_id: int) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()

    def set_video_status(self, video_id: int, status: str, **extra: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in extra)
        sql = f"UPDATE videos SET status=?{', ' + cols if cols else ''} WHERE id=?"
        self.conn.execute(sql, (status, *extra.values(), video_id))
        self.conn.commit()

    def queue(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM videos WHERE status='queued' ORDER BY id"
        ).fetchall()

    def drafts(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM videos WHERE status='draft' ORDER BY id"
        ).fetchall()

    def uploaded_since(self, iso: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM videos WHERE status='uploaded' AND uploaded_at>=? ORDER BY id",
            (iso,),
        ).fetchall()

    # --- snapshots ---
    def add_snapshot(self, subscribers: int, views: int, videos: int) -> None:
        self.conn.execute(
            "INSERT INTO snapshots(taken_at, subscribers, views, videos) VALUES(?, ?, ?, ?)",
            (_now(), subscribers, views, videos),
        )
        self.conn.commit()

    def last_snapshot(self) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM snapshots ORDER BY id DESC LIMIT 1"
        ).fetchone()
