"""Gewinnspiele, Teilnehmer, Gewinner und Formular-Links (SQLite unter data/pers)."""

from __future__ import annotations

import asyncio
import json
import os

import aiosqlite

from .logic import (
    CANCELLED,
    ENDED,
    RUNNING,
    SCHEDULED,
    Giveaway,
    prizes_from_json,
    prizes_to_json,
)

SESSION_GRACE = 2 * 24 * 3600

COLUMNS = (
    "id, guild_slug, channel_id, creator_id, title, text, prizes, start_ts, end_ts, "
    "status, message_id, created_ts, ended_ts, dirty"
)


def _row(r) -> Giveaway:
    return Giveaway(
        id=r[0],
        guild_slug=r[1],
        channel_id=r[2],
        creator_id=r[3],
        title=r[4],
        text=r[5],
        prizes=prizes_from_json(r[6]),
        start_ts=r[7],
        end_ts=r[8],
        status=r[9],
        message_id=r[10],
        created_ts=r[11],
        ended_ts=r[12],
        dirty=bool(r[13]),
    )


class GiveawayStore:
    def __init__(self, path: str) -> None:
        self.path = path
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def _conn(self) -> aiosqlite.Connection:
        if self._db is None:
            if os.path.dirname(self.path):
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
            self._db = await aiosqlite.connect(self.path)
            await self._db.executescript("""
                CREATE TABLE IF NOT EXISTS giveaways (
                    id TEXT PRIMARY KEY,
                    guild_slug TEXT NOT NULL,
                    channel_id INTEGER NOT NULL,
                    creator_id INTEGER NOT NULL,
                    title TEXT NOT NULL,
                    text TEXT NOT NULL,
                    prizes TEXT NOT NULL,
                    start_ts INTEGER NOT NULL,
                    end_ts INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    message_id INTEGER,
                    created_ts INTEGER NOT NULL,
                    ended_ts INTEGER,
                    dirty INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS giveaways_message ON giveaways (message_id);
                CREATE TABLE IF NOT EXISTS participants (
                    giveaway_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    joined_ts INTEGER NOT NULL,
                    PRIMARY KEY (giveaway_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS winners (
                    giveaway_id TEXT NOT NULL,
                    place INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    drawn_ts INTEGER NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (giveaway_id, place, user_id)
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    guilds TEXT NOT NULL,
                    expires_ts INTEGER NOT NULL
                );
                """)
            await self._db.commit()
        return self._db

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    # ------------------------------------------------------------ giveaways

    async def save(self, g: Giveaway) -> None:
        async with self._lock:
            db = await self._conn()
            await db.execute(
                f"INSERT OR REPLACE INTO giveaways ({COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    g.id,
                    g.guild_slug,
                    g.channel_id,
                    g.creator_id,
                    g.title,
                    g.text,
                    prizes_to_json(g.prizes),
                    g.start_ts,
                    g.end_ts,
                    g.status,
                    g.message_id,
                    g.created_ts,
                    g.ended_ts,
                    int(g.dirty),
                ),
            )
            await db.commit()

    async def get(self, giveaway_id: str) -> Giveaway | None:
        db = await self._conn()
        async with db.execute(
            f"SELECT {COLUMNS} FROM giveaways WHERE id = ?", (giveaway_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row(row) if row else None

    async def by_message(self, message_id: int) -> Giveaway | None:
        db = await self._conn()
        async with db.execute(
            f"SELECT {COLUMNS} FROM giveaways WHERE message_id = ?", (message_id,)
        ) as cur:
            row = await cur.fetchone()
        return _row(row) if row else None

    async def _select(self, where: str, args: tuple) -> list[Giveaway]:
        db = await self._conn()
        async with db.execute(
            f"SELECT {COLUMNS} FROM giveaways WHERE {where}", args
        ) as cur:
            return [_row(r) for r in await cur.fetchall()]

    async def due_to_start(self, now: int) -> list[Giveaway]:
        return await self._select(
            "status = ? AND start_ts <= ? ORDER BY start_ts", (SCHEDULED, now)
        )

    async def due_to_end(self, now: int) -> list[Giveaway]:
        return await self._select(
            "status = ? AND end_ts <= ? ORDER BY end_ts", (RUNNING, now)
        )

    async def dirty(self) -> list[Giveaway]:
        return await self._select("status = ? AND dirty = 1", (RUNNING,))

    async def open_in(self, guilds: list[str]) -> list[Giveaway]:
        """Geplante und laufende Gewinnspiele dieser Gilden (bearbeitbar)."""
        marks = ",".join("?" * len(guilds)) or "''"
        return await self._select(
            f"status IN (?, ?) AND guild_slug IN ({marks}) ORDER BY end_ts",
            (SCHEDULED, RUNNING, *guilds),
        )

    async def ended_in(self, guilds: list[str], since: int) -> list[Giveaway]:
        marks = ",".join("?" * len(guilds)) or "''"
        return await self._select(
            f"status = ? AND ended_ts >= ? AND guild_slug IN ({marks}) "
            "ORDER BY ended_ts DESC",
            (ENDED, since, *guilds),
        )

    async def purge(self, before: int, now: int) -> int:
        """Löscht beendete/abgesagte Gewinnspiele samt Teilnehmern, die vor ``before`` endeten."""
        async with self._lock:
            db = await self._conn()
            old = [
                r[0]
                for r in await (
                    await db.execute(
                        "SELECT id FROM giveaways WHERE status IN (?, ?) "
                        "AND COALESCE(ended_ts, end_ts) < ?",
                        (ENDED, CANCELLED, before),
                    )
                ).fetchall()
            ]
            for gid in old:
                await db.execute(
                    "DELETE FROM participants WHERE giveaway_id = ?", (gid,)
                )
                await db.execute("DELETE FROM winners WHERE giveaway_id = ?", (gid,))
                await db.execute("DELETE FROM giveaways WHERE id = ?", (gid,))
            await db.execute(
                "DELETE FROM sessions WHERE expires_ts < ?", (now - SESSION_GRACE,)
            )
            await db.commit()
            return len(old)

    # --------------------------------------------------------- participants

    async def toggle(self, giveaway_id: str, user_id: int, now: int) -> bool:
        """Meldet an oder ab. Gibt True zurück, wenn der Nutzer jetzt dabei ist."""
        async with self._lock:
            db = await self._conn()
            cur = await db.execute(
                "DELETE FROM participants WHERE giveaway_id = ? AND user_id = ?",
                (giveaway_id, user_id),
            )
            joined = cur.rowcount == 0
            if joined:
                await db.execute(
                    "INSERT INTO participants (giveaway_id, user_id, joined_ts) "
                    "VALUES (?, ?, ?)",
                    (giveaway_id, user_id, now),
                )
            await db.execute(
                "UPDATE giveaways SET dirty = 1 WHERE id = ?", (giveaway_id,)
            )
            await db.commit()
            return joined

    async def participants(self, giveaway_id: str) -> list[int]:
        db = await self._conn()
        async with db.execute(
            "SELECT user_id FROM participants WHERE giveaway_id = ? ORDER BY joined_ts",
            (giveaway_id,),
        ) as cur:
            return [r[0] for r in await cur.fetchall()]

    async def participant_count(self, giveaway_id: str) -> int:
        return len(await self.participants(giveaway_id))

    # -------------------------------------------------------------- winners

    async def set_winners(
        self, giveaway_id: str, winners: dict[int, int], now: int
    ) -> None:
        async with self._lock:
            db = await self._conn()
            for place, user in winners.items():
                await db.execute(
                    "INSERT OR REPLACE INTO winners "
                    "(giveaway_id, place, user_id, drawn_ts, active) VALUES (?, ?, ?, ?, 1)",
                    (giveaway_id, place, user, now),
                )
            await db.commit()

    async def replace_winner(
        self, giveaway_id: str, place: int, user_id: int, now: int
    ) -> None:
        async with self._lock:
            db = await self._conn()
            await db.execute(
                "UPDATE winners SET active = 0 WHERE giveaway_id = ? AND place = ?",
                (giveaway_id, place),
            )
            await db.execute(
                "INSERT OR REPLACE INTO winners "
                "(giveaway_id, place, user_id, drawn_ts, active) VALUES (?, ?, ?, ?, 1)",
                (giveaway_id, place, user_id, now),
            )
            await db.commit()

    async def winners(self, giveaway_id: str) -> dict[int, int]:
        """Aktuelle Gewinner: Platz → Discord-ID."""
        db = await self._conn()
        async with db.execute(
            "SELECT place, user_id FROM winners WHERE giveaway_id = ? AND active = 1",
            (giveaway_id,),
        ) as cur:
            return {r[0]: r[1] for r in await cur.fetchall()}

    async def ever_won(self, giveaway_id: str) -> set[int]:
        """Alle je gezogenen, auch ersetzte (die werden beim Nachziehen übersprungen)."""
        db = await self._conn()
        async with db.execute(
            "SELECT user_id FROM winners WHERE giveaway_id = ?", (giveaway_id,)
        ) as cur:
            return {r[0] for r in await cur.fetchall()}

    # ------------------------------------------------------------- sessions

    async def save_session(
        self, hash_: str, user_id: int, guilds: list[str], expires_ts: int
    ) -> None:
        async with self._lock:
            db = await self._conn()
            await db.execute(
                "INSERT OR REPLACE INTO sessions (hash, user_id, guilds, expires_ts) "
                "VALUES (?, ?, ?, ?)",
                (hash_, user_id, json.dumps(guilds), expires_ts),
            )
            await db.commit()

    async def session(self, hash_: str, now: int) -> tuple[int, list[str]] | None:
        """(Discord-ID, erlaubte Gilden) eines gültigen Links."""
        db = await self._conn()
        async with db.execute(
            "SELECT user_id, guilds, expires_ts FROM sessions WHERE hash = ?", (hash_,)
        ) as cur:
            row = await cur.fetchone()
        # Kulanz: Formulare, die kurz vor Ablauf gespeichert wurden, holt der Bot
        # vielleicht erst später ab (z. B. nach einem Neustart).
        if row is None or row[2] < now - SESSION_GRACE:
            return None
        return row[0], json.loads(row[1])
