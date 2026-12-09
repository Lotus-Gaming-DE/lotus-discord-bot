"""Tagesbericht ohne Erwähnungen, mit Symbolen (Gerrit, 09.12.2026)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord

from lotus_bot.cogs.forever import cog as forever
from lotus_bot.cogs.forever.daily import Identity, badge, build_daily, pack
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
    who = Identity("warrior", 2, "female")
    assert badge(who, EMOJIS) == ("<:class_warrior:1><:race_orc_female:2>", "")


def test_missing_symbols_fall_back_to_words():
    assert badge(Identity("mage", 2, "male"), EMOJIS) == ("", "Orc ♂ Magier")
    assert badge(Identity(None, 8, None), {}) == ("", "Troll")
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
    assert found["grimma"] == Identity("warrior", 2, "female")
    assert found["neu"] == Identity("mage", 5, None)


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
