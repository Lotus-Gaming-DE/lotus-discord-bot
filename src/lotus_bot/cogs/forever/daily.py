"""Tagesbericht je Forever-Gilde: Inhalt und Aufteilung, ohne Discord.

Seit 09.12.2026 (Gerrit): keine Erwähnungen mehr. Jeder Char steht mit
Symbolen für Klasse, Rasse und Geschlecht da, damit man ihn erkennt. Die
Symbole sind Emojis der Bot-Anwendung (``icons.py``). Fehlt ein Symbol, steht
das Wort in Klammern dahinter.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .logic import LEVEL_MILESTONE_POINTS, PROFESSION_SKILL_POINTS, ForeverGuild

# Blizzard-Rassen-IDs (playable-race) → Schlüssel der Symbole.
RACE_KEYS = {
    1: "human",
    2: "orc",
    3: "dwarf",
    4: "nightelf",
    5: "undead",
    6: "tauren",
    7: "gnome",
    8: "troll",
    # Himmelsgeborene (Skyborne), neu in Forever, Horde und Allianz (21.12.2026).
    96: "skyborne",
}
RACE_NAMES_DE = {
    "human": "Mensch",
    "orc": "Orc",
    "dwarf": "Zwerg",
    "nightelf": "Nachtelf",
    "undead": "Untoter",
    "tauren": "Tauren",
    "gnome": "Gnom",
    "troll": "Troll",
    "skyborne": "Himmelsgeborene",
}
GENDER_SIGNS = {"male": "♂", "female": "♀"}
CLASS_NAMES_DE = {
    "warrior": "Krieger",
    "paladin": "Paladin",
    "hunter": "Jäger",
    "rogue": "Schurke",
    "priest": "Priester",
    "shaman": "Schamane",
    "mage": "Magier",
    "warlock": "Hexenmeister",
    "druid": "Druide",
}

# Seitenfarbe des Kastens, wie die Farbmarke der Gilde (www.LotusGaming.de).
ACCENT = {
    "silent-lotus": 0xE26BA8,
    "crimson-lotus": 0xC41E3A,
    "golden-lotus": 0x3B82F6,
}
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag")
WEEKDAYS += ("Sonntag",)
MONTHS = (
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)

# Discord: höchstens 4000 Zeichen Text je Nachricht mit Komponenten.
TEXT_LIMIT = 3800
FOOTER = (
    "-# 🏅 Champion-Punkte gibt es für Fortschritt nach dem Verbinden mit Lotus Link."
)


@dataclass(frozen=True)
class Identity:
    """Woran man einen Char erkennt. ``None`` heißt unbekannt."""

    class_key: str | None = None
    race: str | None = None  # "tauren", "nightelf" ... (RACE_NAMES_DE)
    gender: str | None = None


@dataclass
class Section:
    title: str
    lines: list[str] = field(default_factory=list)


@dataclass
class DailyReport:
    guild: ForeverGuild
    header: str
    sections: list[Section]
    footer: str = FOOTER

    @property
    def accent(self) -> int:
        return ACCENT.get(self.guild.slug, 0x9B59B6)


def badge(who: Identity | None, emojis: dict[str, str]) -> tuple[str, str]:
    """Symbole vor dem Namen und Wörter für fehlende Symbole dahinter."""
    who = who or Identity()
    icons: list[str] = []
    words: list[str] = []
    race = who.race if who.race in RACE_NAMES_DE else None
    if race:
        # Ohne bekanntes Geschlecht (Chars unter Level 10 haben kein Profil)
        # das männliche Bild, Gerrit 21.12.2026.
        gender = who.gender if who.gender in GENDER_SIGNS else "male"
        icon = emojis.get(f"race_{race}_{gender}")
        if icon:
            icons.append(icon)
        else:
            words.append(RACE_NAMES_DE[race])
    elif who.gender in GENDER_SIGNS:
        words.append(GENDER_SIGNS[who.gender])
    if who.class_key:
        icon = emojis.get(f"class_{who.class_key}")
        if icon:
            icons.insert(0, icon)
        else:
            words.append(CLASS_NAMES_DE.get(who.class_key, who.class_key.title()))
    return "".join(icons), " ".join(words)


def char_label(name: str, who: Identity | None, emojis: dict[str, str]) -> str:
    icons, words = badge(who, emojis)
    label = f"**{name}**"
    if icons:
        label = f"{icons} {label}"
    if words:
        label += f" ({words})"
    return label


def plus(points: int) -> str:
    return f" · `+{points} Punkte`" if points else ""


def date_line(now: datetime) -> str:
    return f"{WEEKDAYS[now.weekday()]}, {now.day}. {MONTHS[now.month - 1]}"


def build_daily(
    guild: ForeverGuild,
    events: list,
    roster_size: int,
    linked_count: int,
    identities: dict[str, Identity],
    emojis: dict[str, str],
    now: datetime,
    run_names: dict[int, str] | None = None,
) -> DailyReport | None:
    """``identities`` nach Charname (klein), ``run_names`` der Char, unter dem
    die Runs eines Spielers stehen. Ohne Ereignis kein Bericht."""
    if not events:
        return None

    def label(name: str) -> str:
        return char_label(name, identities.get(name.casefold()), emojis)

    stats = [date_line(now)]
    if roster_size:
        stats.append(f"{roster_size} Chars in der Gilde")
        stats.append(f"{linked_count} mit Lotus Link verbunden")
    header = f"## {guild.icon} {guild.name} · Tagesbericht\n-# " + " · ".join(stats)
    sections: list[Section] = []

    # Wer bis zum Bericht schon wieder raus ist, steht nicht im Willkommen.
    joined = sorted(
        (
            e
            for e in events
            if e.kind == "joined"
            and (not identities or e.name.casefold() in identities)
        ),
        key=lambda e: (-e.value, e.name.casefold()),
    )
    if joined:
        sections.append(
            Section(
                "👋 Willkommen in der Gilde",
                [f"{label(e.name)} · Level {e.value}" for e in joined],
            )
        )

    linked = sorted(
        {e.name for e in events if e.kind == "link"}, key=lambda n: n.casefold()
    )
    if linked:
        sections.append(
            Section("🔗 Neu mit Lotus Link verbunden", [label(n) for n in linked])
        )

    top = max(LEVEL_MILESTONE_POINTS)
    level = _best(events, "level", lambda e: e.value == top)
    if level:
        sections.append(
            Section(
                f"🏆 Stufe {top} erreicht",
                [f"{label(name)}{plus(pts)}" for name, _, _, pts, _ in level],
            )
        )

    master = max(PROFESSION_SKILL_POINTS)
    skill = _best(events, "skill", lambda e: e.value >= master)
    if skill:
        sections.append(
            Section(
                f"⚒️ Beruf gemeistert ({master})",
                [
                    f"{label(name)} · {detail}{plus(pts)}"
                    for name, detail, _, pts, _ in skill
                ],
            )
        )

    rank = _best(events, "pvprank")
    if rank:
        sections.append(
            Section(
                "🎖️ Neuer PvP-Rang",
                [
                    f"{label(name)} · {rank_steps(values)}{plus(pts)}"
                    for name, _, _, pts, values in rank
                ],
            )
        )

    ilvl = _best(events, "ilvl")
    if ilvl:
        sections.append(
            Section(
                "🛡️ Ausrüstung",
                [
                    f"{label(name)} · Itemlevel {value}{plus(pts)}"
                    for name, _, value, pts, _ in ilvl
                ],
            )
        )

    # Je Spieler, nicht je Name: Runs von vor dem 09.12. haben keinen Namen.
    names = run_names or {}
    runs: dict[int | None, list] = {}
    for e in events:
        if e.kind == "run":
            runs.setdefault(e.discord_user_id, []).append(e)
    if runs:
        rows = []
        for uid, group in runs.items():
            name = names.get(uid) or next((e.name for e in group if e.name), "")
            rows.append((name, group))
        lines = []
        for name, group in sorted(rows, key=lambda r: (-len(r[1]), r[0].casefold())):
            led = sum(1 for e in group if e.value)
            count = "1 Run" if len(group) == 1 else f"{len(group)} Runs"
            if led:
                count += f", davon {led} geleitet"
            who = label(name) if name else "**Unbekannter Char**"
            lines.append(f"{who} · {count}{plus(sum(e.points for e in group))}")
        sections.append(Section("⚔️ Dungeon-Runs mit Lotus Link", lines))

    if not sections:
        return None
    return DailyReport(guild, header, sections)


def rank_steps(values: list[int]) -> str:
    """``Rang 9`` oder bei mehreren Rängen seit gestern ``Rang 8 und 9``."""
    if len(values) == 1:
        return f"Rang {values[0]}"
    return "Rang " + ", ".join(map(str, values[:-1])) + f" und {values[-1]}"


def _best(
    events: list, kind: str, keep=lambda e: True
) -> list[tuple[str, str, int, int, list[int]]]:
    """Eine Zeile je Char und Wert: höchster Stand, Punkte zusammengezählt,
    dazu alle erreichten Stufen (aufsteigend)."""
    grouped: dict[tuple[str, str], list] = {}
    for e in events:
        if e.kind == kind and keep(e):
            grouped.setdefault((e.name, e.detail), []).append(e)
    rows = [
        (
            name,
            detail,
            max(x.value for x in group),
            sum(x.points for x in group),
            sorted({x.value for x in group}),
        )
        for (name, detail), group in grouped.items()
    ]
    rows.sort(key=lambda row: (-row[2], row[0].casefold()))
    return rows


def pack(report: DailyReport, limit: int = TEXT_LIMIT) -> list[list[str]]:
    """Textblöcke je Nachricht. Ein Abschnitt, der nicht mehr in die Nachricht
    passt, beginnt die nächste. Nur einer, der allein zu lang ist, wird geteilt
    und geht mit "(Fortsetzung)" weiter."""
    messages: list[list[str]] = [[report.header]]
    size = len(report.header)

    def add(block: str) -> None:
        nonlocal size
        if size + len(block) > limit:
            messages.append([])
            size = 0
        messages[-1].append(block)
        size += len(block)

    for section in report.sections:
        title = f"### {section.title}"
        whole = "\n".join([title, *section.lines])
        if size + len(whole) <= limit or len(whole) <= limit:
            add(whole)
            continue
        block: list[str] = [title]
        for line in section.lines:
            candidate = "\n".join(block + [line])
            if size + len(candidate) > limit and len(block) > 1:
                add("\n".join(block))
                block = [f"### {section.title} (Fortsetzung)"]
            block.append(line)
        add("\n".join(block))
    add(report.footer)
    return messages
