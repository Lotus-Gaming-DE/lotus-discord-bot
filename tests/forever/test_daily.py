"""Tagesbericht ohne Erwähnungen, mit Symbolen (Gerrit, 09.12.2026)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest

from lotus_bot.cogs.forever import cog as forever
from lotus_bot.cogs.forever.daily import (
    RACE_NAMES_DE,
    Identity,
    badge,
    build_daily,
    pack,
)
from lotus_bot.cogs.forever.icons import bundled_images, sync_emojis
from lotus_bot.cogs.forever.logic import GUILDS_BY_SLUG
from lotus_bot.cogs.forever.registry import (
    GuildMember,
    LinkedCharacter,
    Progress,
    RunAttendance,
    Snapshot,
    progress_of,
)
from lotus_bot.cogs.forever.store import DailyEvent

from .test_forever import CRIMSON, ME, T0, char, daily, member, setup  # noqa: F401

NOW = datetime(2026, 12, 9, 9, 0, tzinfo=timezone.utc)
GUILD = GUILDS_BY_SLUG[CRIMSON]
EMOJIS = {
    "class_warrior": "<:class_warrior:1>",
    "race_orc_female": "<:race_orc_female:2>",
}


def event(kind, name, value=0, points=0, detail="", uid=ME, eid=1):
    return DailyEvent(eid, CRIMSON, kind, uid, name, value, points, detail)


def test_symbols_show_class_race_and_gender():
    who = Identity("warrior", "orc", "female")
    assert badge(who, EMOJIS) == ("<:class_warrior:1><:race_orc_female:2>", "")


def test_missing_symbols_fall_back_to_words():
    assert badge(Identity("mage", "orc", "male"), EMOJIS) == ("", "Orc Magier")
    assert badge(Identity(None, "troll", None), {}) == ("", "Troll")
    assert badge(Identity(None, None, "female"), {}) == ("", "♀")
    assert badge(None, {}) == ("", "")


def test_only_level_60_and_profession_300_are_shown():
    events = [
        event("level", "Alt", 40, 10),  # vor der Umstellung gespeichert
        event("level", "Max", 60, 50),
        event("skill", "Max", 225, 12, "Schneiderei"),
        event("skill", "Max", 300, 25, "Alchemie"),
        event("hk", "Max", 500, 6),
    ]
    report = build_daily(GUILD, events, 10, 5, {}, {}, NOW)
    text = "\n".join("\n".join(blocks) for blocks in pack(report))
    assert "Max" in text and "Alt" not in text
    assert "Alchemie" in text and "Schneiderei" not in text
    assert "Siege" not in text
    assert "Mittwoch, 9. Dezember" in text


def test_a_report_with_only_hidden_events_is_none():
    assert build_daily(GUILD, [event("hk", "Max", 500)], 1, 1, {}, {}, NOW) is None
    assert build_daily(GUILD, [], 1, 1, {}, {}, NOW) is None


def test_long_reports_go_on_in_the_next_message():
    events = [event("joined", f"Char{i:03}", 10, eid=i) for i in range(200)]
    report = build_daily(GUILD, events, 200, 0, {}, EMOJIS, NOW)
    messages = pack(report, limit=1000)
    assert len(messages) > 2
    assert all(sum(len(b) for b in blocks) <= 1000 for blocks in messages)
    text = "\n".join("\n".join(blocks) for blocks in messages)
    assert all(f"Char{i:03}" in text for i in range(200))
    assert "(Fortsetzung)" in text and messages[-1][-1] == report.footer


@pytest.mark.parametrize("race", sorted(RACE_NAMES_DE))
@pytest.mark.parametrize("gender", ["male", "female"])
def test_every_race_and_gender_has_its_portrait(race, gender):
    key = f"race_{race}_{gender}"
    assert key in set(bundled_images())
    icons_, words = badge(Identity("druid", race, gender), {key: "<:r:1>"})
    assert icons_ == "<:r:1>" and "♀" not in words and "♂" not in words


def test_without_a_known_gender_the_male_portrait_is_shown():
    # Chars unter Level 10 haben kein Profil, nur die Rasse aus der Gildenliste.
    emojis = {**EMOJIS, "race_orc_male": "<:race_orc_male:3>"}
    assert badge(Identity("warrior", "orc", None), emojis) == (
        "<:class_warrior:1><:race_orc_male:3>",
        "",
    )


def test_skyborne_is_race_96():
    snapshot = Snapshot(
        (),
        (GuildMember(CRIMSON, 1001, "Baum", 30, 4, "druid", 96, None, "male"),),
        (),
        frozenset({CRIMSON}),
        {},
    )
    found = forever.identities_of(snapshot)[CRIMSON]
    assert found["baum"] == Identity("druid", "skyborne", "male")


def test_who_left_before_the_report_is_not_welcomed():
    events = [event("joined", "Bleibt", 30, eid=1), event("joined", "Weg", 53, eid=2)]
    report = build_daily(GUILD, events, 2, 0, {"bleibt": Identity("mage")}, EMOJIS, NOW)
    text = "\n".join("\n".join(b) for b in pack(report))
    assert "Bleibt" in text and "Weg" not in text


def test_members_get_race_and_gender_from_their_profile_name():
    snapshot = Snapshot(
        (),
        (
            # Forever-ID passte nicht, der Rassenname aus dem Profil zählt.
            GuildMember(
                CRIMSON, 1001, "Nywera", 60, 4, "druid", 99, "tauren", "female"
            ),
            GuildMember(CRIMSON, 1002, "Bolzen", 57, 6, "rogue", None, "orc", "male"),
            GuildMember(CRIMSON, 1003, "Alt", 57, 6, "rogue", 8),
        ),
        (),
        frozenset({CRIMSON}),
        {},
    )
    found = forever.identities_of(snapshot)[CRIMSON]
    assert found["nywera"] == Identity("druid", "tauren", "female")
    assert found["bolzen"] == Identity("rogue", "orc", "male")
    assert found["alt"] == Identity("rogue", "troll", None)


def test_a_section_that_fits_moves_whole_to_the_next_message():
    events = [event("joined", f"Char{i:03}", 10, eid=i) for i in range(30)]
    events += [event("level", f"Max{i}", 60, 50, eid=100 + i) for i in range(3)]
    report = build_daily(GUILD, events, 30, 0, {}, EMOJIS, NOW)
    first = sum(len(b) for b in pack(report, limit=100000)[0][:2])
    messages = pack(report, limit=first + 40)
    text = "\n".join("\n".join(blocks) for blocks in messages)
    assert "(Fortsetzung)" not in text
    assert sum("Max" in b for b in messages[1]) == 1  # Abschnitt komplett
    assert all("Max" not in b for b in messages[0])


def test_identities_take_gender_from_the_linked_profile():
    snapshot = Snapshot(
        (LinkedCharacter(1, 1001, ME, "Grimma", 60, CRIMSON),),
        (
            GuildMember(CRIMSON, 1001, "Grimma", 60, 4, "warrior", 2),
            GuildMember(CRIMSON, 1002, "Neu", 12, 6, "mage", 5),
        ),
        (),
        frozenset({CRIMSON}),
        {1: Progress(race_id=2, gender="female")},
    )
    found = forever.identities_of(snapshot)[CRIMSON]
    assert found["grimma"] == Identity("warrior", "orc", "female")
    assert found["neu"] == Identity("mage", "undead", None)


def test_the_report_is_a_coloured_box():
    report = build_daily(GUILD, [event("level", "Max", 60, 50)], 1, 1, {}, {}, NOW)
    [view] = forever.daily_views(report)
    [box] = view.children
    assert isinstance(box, discord.ui.Container)
    assert box.accent_colour == discord.Colour(0xC41E3A)
    assert "`+50 Punkte`" in forever.view_text(view)


def test_progress_rows_bring_race_and_gender():
    assert progress_of(None, None, None, "[]", 2, "female") == Progress(
        race_id=2, gender="female"
    )
    assert progress_of(None, None, None, "[]", 2, "other").gender is None


async def test_runs_are_listed_under_the_players_main_char(daily):  # noqa: F811
    cog, bot, registry, channel = daily
    registry.linked = [char(cid=1, level=60, name="Hauptchar"), char(cid=2, level=20)]
    registry.members = [member(cid=1, level=60, name="Hauptchar"), member(cid=2)]
    await cog.sync(T0)
    registry.runs = [RunAttendance(1, ME, True, T0 + timedelta(minutes=5))]
    snapshot = await cog.sync(T0 + timedelta(hours=1))
    await cog.post_daily(snapshot, T0 + timedelta(hours=2))
    text = "\n".join(channel.sent)
    assert "**Hauptchar** · 1 Run, davon 1 geleitet" in text
    assert "<@" not in text


class FakeEmoji:
    def __init__(self, name):
        self.name = name

    def __str__(self):
        return f"<:{self.name}:9>"


async def test_missing_symbols_are_uploaded_once():
    created = []

    async def fetch():
        return [FakeEmoji("class_mage")]

    async def create(name, image):
        if name == "broken":
            raise discord.HTTPException(SimpleNamespace(status=400, reason="x"), "bad")
        created.append(name)
        return FakeEmoji(name)

    client = SimpleNamespace(
        fetch_application_emojis=fetch, create_application_emoji=create
    )
    images = {"class_mage": b"1", "class_rogue": b"2", "broken": b"3"}
    found = await sync_emojis(client, images)
    assert created == ["class_rogue"]
    assert found == {"class_mage": "<:class_mage:9>", "class_rogue": "<:class_rogue:9>"}
    assert await sync_emojis(SimpleNamespace(), images) == {}


async def test_symbols_stay_away_when_discord_fails():
    async def fetch():
        raise discord.HTTPException(SimpleNamespace(status=500, reason="x"), "down")

    assert await sync_emojis(SimpleNamespace(fetch_application_emojis=fetch), {}) == {}


def test_class_symbols_are_bundled(tmp_path):
    assert {"class_warrior", "class_druid"} <= set(bundled_images())
    assert bundled_images(tmp_path / "missing") == {}


def test_several_pvp_ranks_since_yesterday_are_named():
    events = [
        event("pvprank", "Catori", 8, 6, eid=1),
        event("pvprank", "Catori", 9, 12, eid=2),
    ]
    report = build_daily(GUILD, events, 1, 1, {}, {}, NOW)
    text = "\n".join("\n".join(b) for b in pack(report))
    assert "Rang 8 und 9" in text and "+18" in text


def test_old_runs_without_name_are_split_by_player():
    events = [
        event("run", "", 1, 5, uid=1, eid=1),
        event("run", "", 0, 3, uid=1, eid=2),
        event("run", "", 0, 3, uid=2, eid=3),
    ]
    report = build_daily(
        GUILD, events, 1, 1, {}, {}, NOW, run_names={1: "Tharok", 2: "Anita"}
    )
    text = "\n".join("\n".join(b) for b in pack(report))
    assert "**Tharok** · 2 Runs, davon 1 geleitet · `+8 Punkte`" in text
    assert "**Anita** · 1 Run · `+3 Punkte`" in text


def test_main_char_is_the_highest_linked_char():
    snapshot = Snapshot(
        (
            LinkedCharacter(1, 1001, ME, "Twink", 20, CRIMSON),
            LinkedCharacter(2, 1002, ME, "Main", 58, CRIMSON),
        ),
        (GuildMember(CRIMSON, 1002, "Main", 60, 4),),
        (),
        frozenset({CRIMSON}),
    )
    assert forever.main_chars(snapshot) == {ME: "Main"}
