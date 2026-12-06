"""Gewinnspiele: reine Regeln (Plätze, Ziehung, Texte). Kein Discord, keine Uhr."""

from __future__ import annotations

import json
import random
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from lotus_bot.cogs.forever.logic import GUILDS_BY_SLUG

# Chat-Kanäle der Gilden (Gerrit 05.12.2026). Nur Mitglieder mit Gildenrolle sehen sie.
CHANNELS: dict[str, int] = {
    "crimson-lotus": 1574470256871608370,
    "silent-lotus": 1556830010277503007,
    "golden-lotus": 1556830232361705482,
}
# Farben wie die Menüpunkte auf www.LotusGaming.de.
COLORS: dict[str, int] = {
    "silent-lotus": 0xFF5FA2,
    "crimson-lotus": 0xD8343F,
    "golden-lotus": 0x3A7BD5,
}
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
# Teilnehmer und Gewinner bleiben so lange nach dem Ende gespeichert (Datenschutzerklärung der Website).
KEEP_DAYS = 90
# So lange lassen sich Plätze neu ziehen.
REROLL_DAYS = 14

SCHEDULED, RUNNING, ENDED, CANCELLED = "scheduled", "running", "ended", "cancelled"


@dataclass(frozen=True)
class Prize:
    name: str
    count: int


@dataclass
class Giveaway:
    id: str
    guild_slug: str
    channel_id: int
    creator_id: int
    title: str
    text: str
    prizes: list[Prize]
    start_ts: int
    end_ts: int
    status: str = SCHEDULED
    message_id: int | None = None
    created_ts: int = 0
    ended_ts: int | None = None
    dirty: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def places(self) -> list[tuple[int, str]]:
        return places(self.prizes)

    @property
    def guild_name(self) -> str:
        guild = GUILDS_BY_SLUG.get(self.guild_slug)
        return guild.name if guild else self.guild_slug


def prizes_to_json(prizes: Iterable[Prize]) -> str:
    return json.dumps([{"name": p.name, "count": p.count} for p in prizes])


def prizes_from_json(raw: str) -> list[Prize]:
    return [Prize(str(p["name"]), int(p["count"])) for p in json.loads(raw)]


def places(prizes: Iterable[Prize]) -> list[tuple[int, str]]:
    """Plätze in Reihenfolge: Platz 1 ist der erste Preis, ein Preis mit Anzahl 4 belegt 4 Plätze."""
    out: list[tuple[int, str]] = []
    for prize in prizes:
        for _ in range(prize.count):
            out.append((len(out) + 1, prize.name))
    return out


def draw(
    participants: Iterable[int],
    count: int,
    exclude: Iterable[int] = (),
    rng: random.Random | None = None,
) -> list[int]:
    """Zieht bis zu ``count`` verschiedene Teilnehmer in zufälliger Reihenfolge.

    Die Reihenfolge ist die Platzierung. Wer in ``exclude`` steht (schon gewonnen),
    wird nicht gezogen. Gibt es zu wenige Teilnehmer, bleiben hintere Plätze leer."""
    rng = rng or random.SystemRandom()
    skip = set(exclude)
    pool = sorted({p for p in participants if p not in skip})
    return rng.sample(pool, min(count, len(pool)))


def place_label(first: int, count: int) -> str:
    return f"Platz {first}–{first + count - 1}" if count > 1 else f"Platz {first}"


def medal(place: int) -> str:
    return MEDALS.get(place, "🎁")


def prize_lines(prizes: Iterable[Prize]) -> str:
    lines, first = [], 1
    for prize in prizes:
        lines.append(
            f"{medal(first)} **{place_label(first, prize.count)}:** {prize.name}"
        )
        first += prize.count
    return "\n".join(lines)


def winner_lines(
    giveaway: Giveaway,
    winners: dict[int, int],
    name_of: Callable[[int], str],
) -> str:
    """Eine Zeile je Platz. ``winners``: Platz → Discord-ID (nur aktuelle Gewinner)."""
    lines = []
    empty = []
    for place, prize in giveaway.places:
        user = winners.get(place)
        if user is None:
            empty.append(place)
            continue
        lines.append(f"{medal(place)} **Platz {place}:** {name_of(user)} · {prize}")
    if empty:
        label = (
            place_label(empty[0], len(empty))
            if _consecutive(empty)
            else ", ".join(f"Platz {p}" for p in empty)
        )
        lines.append(f"▫️ {label}: nicht vergeben (zu wenige Teilnehmer)")
    return "\n".join(lines)


def _consecutive(numbers: list[int]) -> bool:
    return numbers == list(range(numbers[0], numbers[0] + len(numbers)))


def result_text(
    giveaway: Giveaway, winners: dict[int, int], name_of: Callable[[int], str]
) -> str:
    if not winners:
        return (
            f"🎁 **{giveaway.title}** ist vorbei. "
            "Leider hat niemand teilgenommen, es gibt keine Gewinner."
        )
    return (
        f"🎉 **Gewinner von {giveaway.title}**\n"
        f"{winner_lines(giveaway, winners, name_of)}\n\n"
        f"Glückwunsch! Für die Übergabe meldet euch bei {name_of(giveaway.creator_id)}."
    )


def winner_dm(giveaway: Giveaway, place: int, prize: str, creator: str) -> str:
    return (
        f"🎉 Du hast beim Gewinnspiel **{giveaway.title}** ({giveaway.guild_name}) gewonnen: "
        f"Platz {place}, {prize}.\nFür die Übergabe meldest du dich bei {creator}."
    )
