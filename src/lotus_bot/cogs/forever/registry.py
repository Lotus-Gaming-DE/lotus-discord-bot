"""Liest die Battle.net-Verbindungen aus Lotus Link (nur lesen).

Lotus Link ist der einzige Dienst, der Blizzard zu WoW Forever abfragt. Er stellt
für diesen Bot die Ansichten ``registry_api.*`` bereit (Lotus Link, design D4
und D29). Der Bot meldet sich mit einem eigenen Login an, der nur diese
Ansichten lesen darf.
"""

from __future__ import annotations

import json
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from lotus_bot.log_setup import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class LinkedCharacter:
    """Ein per Battle.net-Login nachgewiesener Char (der „Claim“)."""

    character_id: int
    blizzard_id: int
    discord_user_id: int
    name: str
    level: int
    guild_slug: str | None


@dataclass(frozen=True)
class GuildMember:
    """Ein Eintrag der Gildenliste. Beweist keinen Besitz."""

    guild_slug: str
    blizzard_id: int
    name: str
    level: int
    rank: int
    class_key: str | None = None
    race_id: int | None = None
    # Aus dem Charakterprofil (lotus-link 0024): "tauren", "female" ...
    race: str | None = None
    gender: str | None = None


@dataclass(frozen=True)
class RunAttendance:
    """Teilnahme an einem Run, den der Organisator als stattgefunden markiert hat."""

    run_id: int
    discord_user_id: int
    is_organizer: bool
    recorded_at: datetime


@dataclass(frozen=True)
class Progress:
    """Fortschritt eines verbundenen Chars (Lotus Link, design D31).

    ``None`` heißt „unbekannt“, nicht null. ``professions`` bildet die
    Berufs-ID auf (Name, Skill) ab.
    """

    average_item_level: int | None = None
    honorable_kills: int | None = None
    pvp_rank: int | None = None
    professions: tuple[tuple[int, str, int], ...] = ()
    race_id: int | None = None
    gender: str | None = None


@dataclass(frozen=True)
class Snapshot:
    linked: tuple[LinkedCharacter, ...]
    members: tuple[GuildMember, ...]
    runs: tuple[RunAttendance, ...]
    # Gilden, deren Liste Lotus Link schon einmal geladen hat. Ohne Liste gibt
    # es keinen Sync-Report, sonst stünde dort jeder als „ohne Claim“.
    rosters_loaded: frozenset[str]
    # Lotus-Link-Char-ID → Fortschritt. Leer, solange Lotus Link ihn nicht liefert.
    progress: dict[int, Progress] = field(default_factory=dict)


class Registry(Protocol):
    async def snapshot(
        self, guild_slugs: list[str], host_discord_guild_id: int
    ) -> Snapshot: ...

    async def link_marker(self) -> tuple: ...

    async def close(self) -> None: ...


LINKED_SQL = """
SELECT c.id, c.blizzard_character_id, p.discord_user_id, c.name, c.level, g.slug,
       c.slug
  FROM registry_api.characters c
  JOIN registry_api.players p ON p.id = c.player_id
  LEFT JOIN registry_api.guilds g ON g.id = c.guild_id
 WHERE c.region = 'eu'
"""

MEMBERS_SQL = """
SELECT g.slug, m.blizzard_character_id, m.name, m.level, m.rank, m.class_key,
       m.slug, {race}, {looks}
  FROM registry_api.guild_members m
  JOIN registry_api.guilds g ON g.id = m.guild_id
 WHERE g.region = 'eu' AND g.slug = ANY($1::text[])
"""

ROSTERS_SQL = """
SELECT slug FROM registry_api.guilds
 WHERE region = 'eu' AND slug = ANY($1::text[]) AND roster_synced_at IS NOT NULL
"""

PROGRESS_SQL = """
SELECT character_id, average_item_level, honorable_kills, pvp_rank, professions,
       {extra}
  FROM registry_api.character_progress
"""

# Rasse und Geschlecht kamen mit lotus-link Migration 0023 (09.12.2026). Ein
# älteres Lotus Link ohne die Spalten liefert sie einfach nicht.
RACE_SQL = """
SELECT count(*) FROM information_schema.columns
 WHERE table_schema = 'registry_api' AND table_name = 'guild_members'
   AND column_name = 'race_id'
"""

# Rasse (als Name) und Geschlecht aller Mitglieder kamen mit lotus-link
# Migration 0024 (10.12.2026).
LOOKS_SQL = """
SELECT count(*) FROM information_schema.columns
 WHERE table_schema = 'registry_api' AND table_name = 'guild_members'
   AND column_name = 'gender'
"""

# Billiger Fingerabdruck der verbundenen Chars: ändert sich, sobald jemand
# einen Char verbindet, trennt oder ein verbundener Char die Gilde wechselt.
MARKER_SQL = """
SELECT count(*), coalesce(max(c.id), 0), coalesce(sum(c.player_id), 0),
       coalesce(sum(c.guild_id), 0)
  FROM registry_api.characters c
 WHERE c.region = 'eu' AND c.player_id IS NOT NULL
"""

RUNS_SQL = """
SELECT a.run_id, p.discord_user_id, a.is_organizer, a.recorded_at
  FROM registry_api.run_attendance a
  JOIN registry_api.players p ON p.id = a.player_id
 WHERE a.host_discord_guild_id = $1
"""


class PgRegistry:
    """Lesezugriff über asyncpg. Die Verbindung entsteht erst bei Bedarf."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._pool = None

    async def _get_pool(self):
        if self._pool is None:
            import asyncpg

            self._pool = await asyncpg.create_pool(
                self._dsn, min_size=0, max_size=2, command_timeout=30
            )
        return self._pool

    async def snapshot(
        self, guild_slugs: list[str], host_discord_guild_id: int
    ) -> Snapshot:
        pool = await self._get_pool()
        async with pool.acquire() as conn:
            has_race = bool(await conn.fetchval(RACE_SQL))
            has_looks = bool(await conn.fetchval(LOOKS_SQL))
            async with conn.transaction(readonly=True, isolation="repeatable_read"):
                linked = await conn.fetch(LINKED_SQL)
                members = await conn.fetch(
                    MEMBERS_SQL.format(
                        race="m.race_id" if has_race else "NULL",
                        looks="m.race, m.gender" if has_looks else "NULL, NULL",
                    ),
                    guild_slugs,
                )
                loaded = await conn.fetch(ROSTERS_SQL, guild_slugs)
                runs = await conn.fetch(RUNS_SQL, host_discord_guild_id)
            # Außerhalb der Transaktion: Ein Fehler hier darf sie nicht abbrechen.
            progress = await self._progress(conn, has_race)
        member_ids, linked_ids = matching_ids(
            [(r[1], r[2], r[6]) for r in members],
            [(r[1], r[3], r[6]) for r in linked],
        )
        return Snapshot(
            linked=tuple(
                LinkedCharacter(r[0], i, r[2], r[3], r[4], r[5])
                for r, i in zip(linked, linked_ids)
            ),
            members=tuple(
                GuildMember(r[0], i, r[2], r[3], r[4], r[5], r[7], r[8], r[9])
                for r, i in zip(members, member_ids)
            ),
            runs=tuple(
                RunAttendance(r[0], r[1], r[2], r[3])
                for r in runs
                if r[1] is not None  # gelöschte Spieler sind anonymisiert
            ),
            rosters_loaded=frozenset(r[0] for r in loaded),
            progress=progress,
        )

    async def link_marker(self) -> tuple:
        pool = await self._get_pool()
        async with pool.acquire() as conn:
            row = await conn.fetchrow(MARKER_SQL)
        return tuple(row)

    @staticmethod
    async def _progress(conn, has_race: bool = False) -> dict[int, Progress]:
        """Eigene Abfrage: Ein älteres Lotus Link ohne diese Ansicht stört nichts."""
        extra = "race_id, gender" if has_race else "NULL, NULL"
        try:
            rows = await conn.fetch(PROGRESS_SQL.format(extra=extra))
        except Exception as exc:  # z. B. UndefinedTableError vor dem Update
            logger.info("[ForeverCog] Kein Fortschritt aus Lotus Link: %s", exc)
            return {}
        return {r[0]: progress_of(r[1], r[2], r[3], r[4], r[5], r[6]) for r in rows}


def _same_char(name_a: str, slug_a: str | None, name_b: str, slug_b: str | None):
    if slug_a and slug_b and slug_a.casefold() == slug_b.casefold():
        return True
    return name_a.casefold() == name_b.casefold()


def _stand_in(slug: str | None, name: str) -> int:
    """Stabile negative Ersatz-ID, die keiner echten Blizzard-ID gleicht."""
    return -(zlib.crc32((slug or name).casefold().encode()) + 1)


def matching_ids(
    members: list[tuple[int, str, str | None]],
    linked: list[tuple[int, str, str | None]],
) -> tuple[list[int], list[int]]:
    """IDs zum Abgleich von Gildenliste und Verbindungen (je ``(id, name, slug)``).

    Blizzard vergibt Char-IDs nur je Realm eindeutig (lotus-link
    docs/forever-api.md, 01.12.2026): Ein verbundener Char eines anderen Realms
    kann dieselbe ID tragen wie ein Gildenmitglied. Der Abgleich läuft im Bot
    überall über die ID. Deshalb bekommt hier jeder Char, dessen ID schon ein
    anderer Char (anderer Name und Slug) trägt, eine eigene Ersatz-ID.
    Mitglieder behalten ihre ID, solange sie in den Gildenlisten eindeutig ist,
    damit die gespeicherte Liste (Beitritte/Austritte) stabil bleibt.
    """
    by_id: dict[int, list[tuple[str, str | None]]] = {}
    for blizzard_id, name, slug in members:
        by_id.setdefault(blizzard_id, []).append((name, slug))
    member_ids = []
    for blizzard_id, name, slug in members:
        others = by_id[blizzard_id]
        clash = any(not _same_char(name, slug, n, s) for n, s in others)
        member_ids.append(_stand_in(slug, name) if clash else blizzard_id)
    linked_ids = []
    for blizzard_id, name, slug in linked:
        others = by_id.get(blizzard_id)
        if not others:
            linked_ids.append(blizzard_id)
            continue
        same = [n for n, s in others if _same_char(name, slug, n, s)]
        if not same:
            linked_ids.append(_stand_in(slug, name))
        elif len(same) == len(others):
            linked_ids.append(blizzard_id)
        else:  # das passende Mitglied hat selbst eine Ersatz-ID
            match = next((n, s) for n, s in others if _same_char(name, slug, n, s))
            linked_ids.append(_stand_in(match[1], match[0]))
    return member_ids, linked_ids


def progress_of(
    item_level, kills, rank, professions, race_id=None, gender=None
) -> Progress:
    if isinstance(professions, str):
        professions = json.loads(professions)
    skills = []
    for entry in professions or ():
        try:
            skills.append(
                (int(entry["id"]), str(entry.get("name") or ""), int(entry["skill"]))
            )
        except (KeyError, TypeError, ValueError):
            continue
    if gender not in ("male", "female"):
        gender = None
    return Progress(item_level, kills, rank, tuple(skills), race_id, gender)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
