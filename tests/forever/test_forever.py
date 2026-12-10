from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from lotus_bot.cogs.forever import cog as forever
from lotus_bot.cogs.forever.logic import (
    CRIMSON_LAYOUT,
    GUILDS,
    GUILDS_BY_SLUG,
    build_report,
    is_main_rank,
    link_notice,
    milestones_reached,
)
from lotus_bot.cogs.forever.registry import (
    GuildMember,
    LinkedCharacter,
    PgRegistry,
    Progress,
    progress_of,
    RunAttendance,
    Snapshot,
    matching_ids,
)
from lotus_bot.cogs.forever.store import ForeverStore

T0 = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
CRIMSON = "crimson-lotus"
ME, OTHER = 111, 222


def char(cid=1, level=30, user=ME, guild=CRIMSON, name=None):
    return LinkedCharacter(cid, 1000 + cid, user, name or f"Char{cid}", level, guild)


def member(cid=1, level=30, rank=7, guild=CRIMSON, name=None):
    return GuildMember(guild, 1000 + cid, name or f"Char{cid}", level, rank)


class FakeRegistry:
    def __init__(self):
        self.linked = []
        self.members = []
        self.runs = []
        self.loaded = {CRIMSON}
        self.progress = {}
        self.marker_fails = False

    async def snapshot(self, guild_slugs, host):
        return Snapshot(
            tuple(self.linked),
            tuple(self.members),
            tuple(self.runs),
            frozenset(self.loaded),
            dict(self.progress),
        )

    async def link_marker(self):
        if self.marker_fails:
            raise RuntimeError("db down")
        return (len(self.linked), tuple(c.character_id for c in self.linked))

    async def close(self):
        pass


class FakeChampion:
    def __init__(self):
        self.calls = []
        self.fail = False

    async def update_user_score(self, user_id, delta, reason):
        if self.fail:
            raise RuntimeError("db locked")
        self.calls.append((user_id, delta, reason))
        return delta


class FakeMessage:
    def __init__(self, message_id, content):
        self.id = message_id
        self.content = content
        self.edits = []
        self.deleted = False

    async def edit(self, **kwargs):
        self.edits.append(kwargs)

    async def delete(self):
        self.deleted = True


class FakeChannel:
    def __init__(self, channel_id=forever.DEFAULT_LOG_CHANNEL_ID):
        self.id = channel_id
        self.sent = []
        self.kwargs = []
        self.messages = []

    async def send(self, content=None, **kwargs):
        if content is None and "view" in kwargs:  # Tagesbericht als Kasten
            content = forever.view_text(kwargs["view"])
        self.sent.append(content)
        self.kwargs.append(kwargs)
        # Erster Kanal zählt 1, 2, …; weitere Kanäle eigene Bereiche (IDs eindeutig).
        offset = (
            0 if self.id == forever.DEFAULT_LOG_CHANNEL_ID else self.id % 1000 * 1000
        )
        message = FakeMessage(offset + len(self.sent), content)
        self.messages.append(message)
        return message

    async def fetch_message(self, message_id):
        for message in self.messages:
            if message.id == message_id and not message.deleted:
                return message
        raise discord.NotFound(MagicMock(status=404), "unknown message")


class FakeBot:
    main_guild_id = 42

    def __init__(self):
        self.champion = FakeChampion()
        self.channel = FakeChannel()
        # Eigene Log-Kanäle der Gilden (Silent, Golden), Crimson = gemeinsamer.
        self.channels = {self.channel.id: self.channel}
        for guild in GUILDS_BY_SLUG.values():
            if guild.log_channel_id is not None:
                self.channels[guild.log_channel_id] = FakeChannel(guild.log_channel_id)
        self.guild = None
        self.users: dict[int, str] = {}
        self.fetched: list[int] = []

    def get_cog(self, name):
        return self.champion if name == "ChampionCog" else None

    def get_channel(self, channel_id):
        return self.channels.get(channel_id)

    def log_of(self, slug):
        guild = GUILDS_BY_SLUG[slug]
        return self.channels[guild.log_channel_id or forever.DEFAULT_LOG_CHANNEL_ID]

    def get_guild(self, guild_id):
        return self.guild

    async def fetch_user(self, user_id):
        """Discord kennt jeden Nutzer per ID, auch wenn er den Server verlassen hat."""
        self.fetched.append(user_id)
        if user_id not in self.users:
            raise discord.NotFound(MagicMock(status=404), "unknown user")
        return SimpleNamespace(id=user_id, name=self.users[user_id])


@pytest.fixture
async def setup(tmp_path):
    bot = FakeBot()
    registry = FakeRegistry()
    store = ForeverStore(str(tmp_path / "forever.db"))
    cog = forever.ForeverCog(bot, registry, store, start_loop=False)
    yield cog, bot, registry
    await store.close()


def points(bot):
    return sorted((user, delta) for user, delta, _ in bot.champion.calls)


def test_milestones_only_count_after_the_baseline():
    # Im Softcore zählt nur Stufe 60 (Gerrit, 09.12.2026).
    assert milestones_reached(34, 41) == []
    assert milestones_reached(60, 60) == []
    assert milestones_reached(19, 60) == [60]


async def test_already_linked_char_starts_now_without_back_pay(setup):
    cog, bot, registry = setup
    registry.linked = [char(level=45)]
    registry.members = [member(level=45)]
    await cog.sync(T0)
    assert bot.champion.calls == []
    assert len(bot.channel.sent) == 1 and f"<@{ME}>" in bot.channel.sent[0]


async def test_level_reached_after_linking_gives_points_once(setup):
    cog, bot, registry = setup
    registry.linked = [char(level=54)]
    await cog.sync(T0)
    registry.linked = [char(level=59)]
    await cog.sync(T0 + timedelta(minutes=5))
    assert points(bot) == []  # unter 60 kein Meilenstein mehr
    registry.linked = [char(level=60)]
    await cog.sync(T0 + timedelta(minutes=10))
    await cog.sync(T0 + timedelta(minutes=20))
    assert points(bot) == [(ME, 50)]


async def test_roster_level_counts_when_it_is_fresher(setup):
    cog, bot, registry = setup
    registry.linked = [char(level=59)]
    await cog.sync(T0)
    registry.members = [member(level=60)]
    await cog.sync(T0)
    assert points(bot) == [(ME, 50)]


async def test_twinks_count_fully(setup):
    cog, bot, registry = setup
    registry.linked = [char(1, level=59), char(2, level=59)]
    await cog.sync(T0)
    registry.linked = [char(1, level=60), char(2, level=60)]
    await cog.sync(T0)
    assert points(bot) == [(ME, 50), (ME, 50)]


async def test_chars_outside_the_lotus_guilds_are_ignored(setup):
    cog, bot, registry = setup
    registry.linked = [char(level=19, guild="other-guild")]
    await cog.sync(T0)
    registry.linked = [char(level=30, guild="other-guild")]
    await cog.sync(T0)
    assert bot.champion.calls == [] and bot.channel.sent == []


async def test_roster_guild_wins_over_the_older_profile(setup):
    cog, bot, registry = setup
    registry.linked = [char(guild=None)]
    registry.members = [member()]
    await cog.sync(T0)
    assert len(bot.channel.sent) == 1


async def test_a_char_that_leaves_is_forgotten_and_starts_anew(setup):
    cog, bot, registry = setup
    registry.linked = [char(level=19)]
    await cog.sync(T0)
    registry.linked = []
    await cog.sync(T0)
    assert await cog.store.tracked() == {}
    registry.linked = [char(level=35)]
    await cog.sync(T0)
    assert bot.champion.calls == []  # neuer Ausgangsstand, keine Nachzahlung


async def test_runs_count_from_the_start_on_this_server(setup):
    cog, bot, registry = setup
    registry.runs = [RunAttendance(1, ME, True, T0 - timedelta(days=1))]
    await cog.sync(T0)
    registry.runs = [
        RunAttendance(1, ME, True, T0 - timedelta(days=1)),
        RunAttendance(2, ME, True, T0 + timedelta(hours=1)),
        RunAttendance(2, OTHER, False, T0 + timedelta(hours=1)),
    ]
    await cog.sync(T0 + timedelta(hours=2))
    await cog.sync(T0 + timedelta(hours=3))
    assert points(bot) == [(ME, 5), (OTHER, 3)]


async def test_failed_points_are_retried(setup):
    cog, bot, registry = setup
    registry.linked = [char(level=59)]
    await cog.sync(T0)
    registry.linked = [char(level=60)]
    bot.champion.fail = True
    await cog.sync(T0)
    bot.champion.fail = False
    await cog.sync(T0)
    assert points(bot) == [(ME, 50)]


def test_report_lists_ranks_that_do_not_match():
    guild = GUILDS_BY_SLUG[CRIMSON]
    members = [
        member(1, rank=4, name="Ohneclaim"),
        member(2, rank=6, name="Neuling"),  # unverbundener Initiate: nicht melden
        member(3, rank=6, name="Verbunden"),
        member(4, rank=4, name="MainEins"),
        member(5, rank=3, name="MainZwei"),
        member(6, rank=5, name="NurTwink", level=50),
    ]
    owner_of = {1003: ME, 1004: OTHER, 1005: OTHER, 1006: ME}
    report = build_report(guild, members, owner_of)
    assert [m.name for m in report.unlinked_ranked] == ["Ohneclaim"]
    assert [(m.name, o) for m, o in report.linked_initiates] == [("Verbunden", ME)]
    assert [(o, [m.name for m in ms]) for o, ms in report.multi_main] == [
        (OTHER, ["MainZwei", "MainEins"])
    ]
    assert [(o, ms[0].name) for o, ms in report.no_main] == [(ME, "NurTwink")]


def test_officer_twink_is_no_second_main():
    guild = GUILDS_BY_SLUG[CRIMSON]
    members = [member(1, rank=1), member(2, rank=CRIMSON_LAYOUT.officer_twink)]
    report = build_report(guild, members, {1001: ME, 1002: ME})
    assert report.empty


async def test_report_skips_guilds_without_a_roster_and_is_posted_once_a_day(setup):
    cog, bot, registry = setup
    registry.members = [
        member(1, rank=4, name="Ohneclaim"),
        member(2, rank=4, name="Silent", guild="silent-lotus"),
    ]
    snapshot = await registry.snapshot([], 0)
    chunks = cog.report_chunks(snapshot)
    assert len(chunks) == 1 and "Ohneclaim" in chunks[0] and "Silent" not in chunks[0]

    morning = datetime(2026, 11, 9, 9, 30, tzinfo=forever.BERLIN)
    assert await cog._report_due(morning - timedelta(hours=2)) is False
    assert await cog._report_due(morning) is True
    await cog.post_report(snapshot, morning)
    assert await cog._report_due(morning + timedelta(hours=1)) is False
    assert await cog._report_due(morning + timedelta(days=1)) is True


async def test_setup_without_database_url_adds_nothing(monkeypatch):
    monkeypatch.delenv("LOTUS_LINK_DATABASE_URL", raising=False)

    class Bot:
        added = []

        async def add_cog(self, cog):
            self.added.append(cog)

    bot = Bot()
    await forever.setup(bot)
    assert bot.added == []


def test_guilds_without_agreed_ranks_get_no_report():
    guild = forever.ForeverGuild("neu", "Neu", 1, "🤍")
    report = build_report(guild, [member(1, rank=2, guild="neu")], {})
    assert report.empty and guild.rank_name(0) == "Rang 1"


def test_silent_lotus_uses_the_shared_rank_names():
    assert GUILDS_BY_SLUG["silent-lotus"].rank_name(5) == "Twink"


# ------------------------------------------------- Rollen, Meldungen, Pings

CRIMSON_ROLE = GUILDS_BY_SLUG[CRIMSON].role_id


class FakeRole:
    def __init__(self, role_id):
        self.id = role_id
        self.members = []


class FakeMember:
    def __init__(self, user_id, guild, roles=()):
        self.id = user_id
        self.name = f"user{user_id}"
        self.bot = False
        self.guild = guild
        self.roles = []
        for role in roles:
            self._give(role)

    def _give(self, role):
        self.roles.append(role)
        role.members.append(self)

    async def add_roles(self, role, reason=None):
        self._give(role)

    async def remove_roles(self, role, reason=None):
        self.roles.remove(role)
        role.members.remove(self)


class FakeGuild:
    id = 42

    def __init__(self):
        self.roles = {g.role_id: FakeRole(g.role_id) for g in GUILDS}
        self.members = {}

    def add(self, user_id, *role_ids):
        member = FakeMember(user_id, self, [self.roles[r] for r in role_ids])
        self.members[user_id] = member
        return member

    def get_role(self, role_id):
        return self.roles.get(role_id)

    def get_member(self, user_id):
        return self.members.get(user_id)

    async def fetch_member(self, user_id):
        if user_id in self.members:
            return self.members[user_id]
        raise discord.NotFound(MagicMock(status=404), "unknown member")


@pytest.fixture
async def world(setup):
    cog, bot, registry = setup
    bot.guild = FakeGuild()
    return cog, bot, registry, bot.guild


def holders(guild, slug=CRIMSON):
    return {m.id for m in guild.roles[GUILDS_BY_SLUG[slug].role_id].members}


async def test_link_posts_a_tagged_card_with_button_and_grants_the_role(world):
    cog, bot, registry, guild = world
    guild.add(ME)
    registry.linked = [char(1, name="Main")]
    registry.members = [member(1, rank=4, name="Main")]
    await cog.sync(T0)

    card = bot.channel.sent[0]
    assert "Crimson Lotus" in card and "Main" in card and f"user{ME}" in card
    assert isinstance(bot.channel.kwargs[0]["view"], forever.ClaimNoticeView)
    assert (await cog.store.notice(1))["kind"] == "link"
    assert holders(guild) == {ME}


async def test_role_leaves_with_the_char_but_only_after_the_grace_period(world):
    cog, bot, registry, guild = world
    guild.add(ME)
    guild.add(OTHER, CRIMSON_ROLE)  # hat die Rolle früher selbst gewählt
    registry.linked = [char(1)]
    registry.members = [member(1, rank=4), member(9, rank=7)]
    await cog.sync(T0)
    assert holders(guild) == {ME, OTHER}  # Übergangsfrist läuft

    registry.members = [member(9, rank=7)]  # Main hat die Gilde verlassen
    await cog.sync(T0 + forever.ROLE_GRACE)
    assert holders(guild) == set()


async def test_roles_stay_when_lotus_link_has_no_roster(world):
    cog, bot, registry, guild = world
    guild.add(OTHER, CRIMSON_ROLE)
    registry.members = []
    await cog.sync(T0 + forever.ROLE_GRACE * 2)
    await cog.sync(T0 + forever.ROLE_GRACE * 3)
    assert holders(guild) == {OTHER}


async def test_stale_profile_does_not_keep_the_role(world):
    cog, bot, registry, guild = world
    guild.add(ME)
    registry.linked = [char(1)]  # Profil sagt noch Crimson
    registry.members = [member(2)]  # die Gildenliste nicht mehr
    await cog.sync(T0)
    assert holders(guild) == set()


async def test_guild_leave_is_reported_with_listed_since_and_new_guild(world):
    cog, bot, registry, guild = world
    registry.loaded = {CRIMSON, "silent-lotus"}
    registry.members = [member(1, rank=4, name="Weg"), member(2), member(3)]
    await cog.sync(T0)
    assert bot.channel.sent == []  # erster Stand, nichts melden

    registry.members = [member(2), member(3), member(1, guild="silent-lotus")]
    await cog.sync(T0 + timedelta(days=3))
    left = [m for m in bot.channel.sent if "Weg" in m]
    assert len(left) == 1
    assert "Crimson Lotus" in left[0] and "Silent Lotus" in left[0]
    assert "2026-11-08" in left[0]


async def test_guild_leave_names_a_claim_owner_who_left_the_server(world):
    cog, bot, registry, guild = world
    bot.users[ME] = "ehemalig"  # nicht mehr auf dem Server, nur per ID abrufbar
    registry.linked = [char(1, name="Weg")]
    registry.members = [member(1, rank=4, name="Weg"), member(2), member(3)]
    await cog.sync(T0)
    bot.channel.sent.clear()

    registry.members = [member(2), member(3)]
    await cog.sync(T0 + timedelta(days=3))
    left = [m for m in bot.channel.sent if "Weg" in m]
    assert len(left) == 1 and f"<@{ME}> (ehemalig)" in left[0]


async def test_names_are_fetched_once_and_unknown_users_keep_the_bare_mention(setup):
    cog, bot, _ = setup
    bot.users[ME] = "einmal"
    await cog.learn_names([ME, ME, OTHER])
    await cog.learn_names([ME])
    assert bot.fetched == [ME, OTHER]
    assert cog.who(ME) == f"<@{ME}> (einmal)"
    assert cog.who(OTHER) == f"<@{OTHER}>"


async def test_implausible_roster_drop_reports_nothing(world):
    cog, bot, registry, guild = world
    registry.members = [member(i) for i in range(1, 21)]
    await cog.sync(T0)
    registry.members = [member(1)]
    await cog.sync(T0)
    assert bot.channel.sent == []


async def test_discord_leave_asks_to_demote_once_and_rejoin_resets(world):
    cog, bot, registry, guild = world
    guild.add(ME)
    registry.linked = [char(1, name="Main"), char(2, name="Neu")]
    registry.members = [
        member(1, rank=4, name="Main"),
        member(2, rank=CRIMSON_LAYOUT.initiate, name="Neu"),
    ]
    await cog.sync(T0)
    bot.channel.sent.clear()
    bot.channel.kwargs.clear()

    left = guild.members.pop(ME)
    await cog.on_member_remove(left)
    await cog.sync(T0)
    demote = [m for m in bot.channel.sent if "Discord verlassen" in m]
    assert len(demote) == 1 and "Main" in demote[0] and "Neu" not in demote[0]
    assert f"<@{ME}> (user{ME})" in demote[0]  # Name trotz Austritt
    assert any(
        isinstance(k.get("view"), forever.DemoteNoticeView) for k in bot.channel.kwargs
    )

    guild.add(ME)
    await cog.sync(T0)
    assert await cog.store.departed() == set()


async def test_report_treats_departed_owners_as_unlinked(setup):
    cog, bot, registry = setup
    registry.linked = [char(1)]
    registry.members = [member(1, rank=4, name="Verwaist")]
    snapshot = await registry.snapshot([], 0)
    assert cog.report_chunks(snapshot) == []
    chunks = cog.report_chunks(snapshot, absent={ME})
    assert "Verwaist" in chunks[0]


async def test_pings_are_collected_hourly_per_guild(world):
    cog, bot, registry, guild = world
    assert await cog.ping_if_due(T0) == 0  # Start: erst sammeln

    registry.linked = [char(1), char(2)]
    registry.members = [member(1), member(2)]
    await cog.sync(T0)
    assert await cog.ping_if_due(T0 + timedelta(minutes=30)) == 0

    assert await cog.ping_if_due(T0 + forever.PING_INTERVAL) == 1
    ping = bot.channel.sent[-1]
    assert f"<@&{CRIMSON_ROLE}>" in ping and "2 neue Claims" in ping
    roles = bot.channel.kwargs[-1]["allowed_mentions"].roles
    assert [r.id for r in roles] == [CRIMSON_ROLE]

    # Schon gepingte Meldungen lösen keinen zweiten Ping aus.
    assert await cog.ping_if_due(T0 + forever.PING_INTERVAL * 2) == 0


def _click(message_id, content, user):
    interaction = MagicMock()
    interaction.message = FakeMessage(message_id, content)
    interaction.user = user
    interaction.response.send_message = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    return interaction


async def test_done_button_needs_guild_leadership_and_works_once(world):
    cog, bot, registry, guild = world
    registry.linked = [char(1)]
    registry.members = [member(1)]
    await cog.sync(T0)
    outsider = SimpleNamespace(
        id=7, roles=[], guild_permissions=SimpleNamespace(manage_guild=False)
    )
    leader = SimpleNamespace(
        id=8,
        roles=[guild.roles[CRIMSON_ROLE]],
        guild_permissions=SimpleNamespace(manage_guild=False),
    )

    click = _click(1, bot.channel.sent[0], outsider)
    await cog.handle_done(click, "In Offi-Note eingetragen")
    click.response.edit_message.assert_not_awaited()

    click = _click(1, bot.channel.sent[0], leader)
    await cog.handle_done(click, "In Offi-Note eingetragen")
    kwargs = click.response.edit_message.await_args.kwargs
    assert kwargs["view"] is None and "<@8>" in kwargs["content"]
    assert await cog.store.open_count(CRIMSON) == 0

    click = _click(1, bot.channel.sent[0], leader)
    await cog.handle_done(click, "In Offi-Note eingetragen")
    click.response.edit_message.assert_not_awaited()


def test_main_ranks_are_guild_master_to_member_without_officer_twink():
    assert [r for r in range(7) if is_main_rank(r, CRIMSON_LAYOUT)] == [0, 1, 3, 4]


def _advice(text):
    return text.splitlines()[-1]


def test_claimed_char_already_on_a_main_rank_needs_no_new_rank():
    crimson = GUILDS_BY_SLUG[CRIMSON]
    advice = _advice(link_notice(char(1), crimson, member(1, rank=1)))
    assert "**Officer**" in advice
    assert "**Member**" not in advice and "**Twink**" not in advice


def test_claimed_char_on_main_rank_next_to_another_main_suggests_a_twink():
    crimson = GUILDS_BY_SLUG[CRIMSON]
    others = [member(2, rank=4)]
    advice = _advice(link_notice(char(1), crimson, member(1, rank=3), others=others))
    assert "**Veteran**" in advice and "**Twink**" in advice


def test_new_char_without_main_rank_becomes_the_member_char():
    crimson = GUILDS_BY_SLUG[CRIMSON]
    for rank in (2, 5, 6):  # Officer Twink, Twink, Initiate
        advice = _advice(link_notice(char(1), crimson, member(1, rank=rank)))
        assert "**Member**" in advice
    advice = _advice(link_notice(char(1), crimson, None))
    assert "**Member**" in advice


async def test_lists_add_the_name_because_discord_hides_unloaded_mentions(world):
    cog, bot, registry, guild = world
    added = guild.add(ME, CRIMSON_ROLE)
    added.name, added.display_name = "*kalmara*", "Anzeigename"
    registry.members = [member(1, rank=4)]
    snapshot = await registry.snapshot([], 0)
    await cog.post_report(snapshot, T0)
    listed = [m for m in bot.channel.sent if f"<@{ME}>" in m]
    assert listed and "\\*kalmara\\*" in listed[0]  # Markdown im Namen bleibt Text
    assert "Anzeigename" not in listed[0]  # nur der feste Nutzername
    assert all(k["allowed_mentions"] is forever.NO_PINGS for k in bot.channel.kwargs)
    assert cog.who(OTHER) == f"<@{OTHER}>"  # unbekannt: nur die Erwähnung


async def test_report_names_the_owner_next_to_the_mention(world):
    cog, bot, registry, guild = world
    guild.add(ME).name = "besitzer"
    registry.linked = [char(1)]
    registry.members = [member(1, rank=CRIMSON_LAYOUT.initiate, name="Neu")]
    snapshot = await registry.snapshot([], 0)
    chunks = cog.report_chunks(snapshot)
    assert f"<@{ME}> (besitzer)" in chunks[0]


# ------------------------------------------------------------ tagesbericht

DAILY_ID = 777


class FakeWoW:
    def __init__(self, channel_id=DAILY_ID):
        self.channel_id = channel_id

    async def get_announcement_channel_id(self):
        return self.channel_id

    async def get_claim_review_channel_id(self):
        return forever.DEFAULT_LOG_CHANNEL_ID


@pytest.fixture
async def daily(setup):
    cog, bot, registry = setup
    daily_channel = FakeChannel()
    wow = FakeWoW()
    bot.get_cog = lambda name: {"ChampionCog": bot.champion, "WoWCog": wow}.get(name)
    bot.channels[DAILY_ID] = daily_channel
    for guild in GUILDS_BY_SLUG.values():
        if guild.daily_channel_id is not None:
            bot.channels[guild.daily_channel_id] = FakeChannel(guild.daily_channel_id)
    return cog, bot, registry, daily_channel


async def test_daily_report_shows_milestone_points_once(daily):
    cog, bot, registry, channel = daily
    registry.linked = [char(level=58)]
    registry.members = [member(level=58), member(cid=2, level=10)]
    await cog.sync(T0)
    registry.linked = [char(level=60)]
    registry.members = [member(level=60), member(cid=2, level=10)]
    snapshot = await cog.sync(T0 + timedelta(hours=1))

    assert await cog.post_daily(snapshot, T0 + timedelta(hours=2)) == 1
    text = channel.sent[0]
    assert "Crimson Lotus" in text and "Char1" in text
    assert "Stufe 60" in text and "+50" in text
    assert "2 Chars" in text and "1 mit Lotus Link" in text
    assert "<@" not in text  # keine Erwähnungen mehr (Gerrit, 09.12.2026)
    assert channel.kwargs[0]["allowed_mentions"] is forever.NO_PINGS

    # gepostet heißt erledigt: am nächsten Tag nichts doppelt
    assert await cog.post_daily(snapshot, T0 + timedelta(days=1)) == 0


async def test_daily_report_greets_new_members_but_not_the_first_roster(daily):
    cog, bot, registry, channel = daily
    registry.members = [member(cid=1)]
    snapshot = await cog.sync(T0)
    assert await cog.post_daily(snapshot, T0) == 0

    registry.members = [member(cid=1), member(cid=2, level=12, name="Neuling")]
    snapshot = await cog.sync(T0 + timedelta(hours=1))
    await cog.post_daily(snapshot, T0 + timedelta(hours=1))
    assert len(channel.sent) == 1 and "Neuling" in channel.sent[0]


async def test_daily_report_lists_new_links_and_runs_in_the_home_guild(daily):
    cog, bot, registry, channel = daily
    golden = "golden-lotus"
    registry.loaded = {CRIMSON, golden}
    registry.linked = [char(cid=1, level=50), char(cid=2, level=20, guild=golden)]
    registry.members = [member(cid=1, level=50), member(cid=2, level=20, guild=golden)]
    await cog.sync(T0)
    registry.runs = [
        RunAttendance(1, ME, True, T0 + timedelta(minutes=5)),
        RunAttendance(2, ME, False, T0 + timedelta(minutes=5)),
    ]
    snapshot = await cog.sync(T0 + timedelta(hours=1))
    await cog.post_daily(snapshot, T0 + timedelta(hours=2))

    crimson = [t for t in channel.sent if "Crimson Lotus" in t]
    gold = bot.channels[GUILDS_BY_SLUG[golden].daily_channel_id].sent
    assert all("Golden Lotus" not in t for t in channel.sent)
    assert len(crimson) == 1 and len(gold) == 1 and "Golden Lotus" in gold[0]
    assert "2 Runs" in crimson[0] and "+8" in crimson[0]
    assert "Runs" not in gold[0] and "Char2" in gold[0]


async def test_daily_report_keeps_events_when_posting_fails(daily):
    cog, bot, registry, channel = daily
    registry.linked = [char()]
    registry.members = [member()]
    snapshot = await cog.sync(T0)

    async def broken(content=None, **kwargs):
        raise discord.HTTPException(MagicMock(status=500), "down")

    channel.send = broken
    assert await cog.post_daily(snapshot, T0) == 0
    assert await cog._report_due(T0 + timedelta(hours=10), key=forever.LAST_DAILY_KEY)
    assert len(await cog.store.pending_events(CRIMSON)) == 1


async def test_daily_report_without_channel_posts_nothing(daily):
    cog, bot, registry, channel = daily
    bot.get_cog = lambda name: None
    registry.linked = [char()]
    registry.members = [member()]
    snapshot = await cog.sync(T0)
    assert await cog.post_daily(snapshot, T0) == 0
    assert len(await cog.store.pending_events(CRIMSON)) == 1


# --------------------------------------------------------------- fortschritt


def prog(ilvl=None, hk=None, rank=None, skills=()):
    return Progress(ilvl, hk, rank, tuple(skills))


async def test_progress_counts_only_above_the_first_seen_value(daily):
    cog, bot, registry, channel = daily
    registry.linked = [char()]
    registry.members = [member()]
    registry.progress = {
        1: prog(ilvl=48, hk=90, rank=0, skills=[(197, "Tailoring", 240)])
    }
    await cog.sync(T0)
    assert bot.champion.calls == []

    registry.progress = {
        1: prog(
            ilvl=56,
            hk=520,
            rank=2,
            skills=[(197, "Tailoring", 300), (185, "Cooking", 300)],
        )
    }
    snapshot = await cog.sync(T0 + timedelta(hours=1))
    await cog.sync(T0 + timedelta(hours=2))  # nichts doppelt
    # Itemlevel 50+55 = 4, Rang 1+2 = 6, Schneiderei 300 = 25. Ehrenhafte
    # Siege zählen nicht mehr (09.12.2026). Kochen ist neu: nur Ausgangsstand.
    assert sum(d for _, d, _ in bot.champion.calls) == 4 + 6 + 25

    await cog.post_daily(snapshot, T0 + timedelta(hours=3))
    text = "\n".join(channel.sent)
    assert "Schneiderei" in text and "+25" in text
    assert "Rang 1 und 2" in text and "Itemlevel 55" in text
    assert "Kochkunst" not in text and "Siege" not in text


async def test_unknown_progress_is_not_zero(daily):
    cog, bot, registry, channel = daily
    registry.linked = [char()]
    registry.members = [member()]
    registry.progress = {1: prog()}
    await cog.sync(T0)
    registry.progress = {1: prog(hk=150)}
    await cog.sync(T0 + timedelta(hours=1))
    assert bot.champion.calls == []  # erster bekannter Wert ist der Ausgangsstand


def test_progress_rows_from_lotus_link_are_read_safely():
    p = progress_of(
        31,
        69,
        0,
        '[{"id": 197, "name": "Tailoring", "skill": 200}, {"name": "kaputt"}]',
    )
    assert p == Progress(31, 69, 0, ((197, "Tailoring", 200),))
    assert progress_of(None, None, None, None) == Progress()


async def test_an_older_lotus_link_without_progress_still_works():
    class Conn:
        async def fetch(self, sql):
            raise RuntimeError("relation does not exist")

    assert await PgRegistry._progress(Conn()) == {}


async def quiet_ticks(cog):
    cog._report_due = AsyncMock(return_value=False)
    cog.ping_if_due = AsyncMock(return_value=0)
    cog.sync = AsyncMock(wraps=cog.sync)
    return cog.sync


async def test_a_new_link_is_reported_within_a_minute(setup):
    cog, bot, registry = setup
    sync = await quiet_ticks(cog)
    assert await cog.tick(T0) is True
    assert await cog.tick(T0 + timedelta(minutes=1)) is False
    registry.linked = [char()]
    assert await cog.tick(T0 + timedelta(minutes=2)) is True
    assert sync.await_count == 2
    assert len(bot.channel.sent) == 1
    assert bot.channel.kwargs[0]["allowed_mentions"].users is False


async def test_without_changes_the_full_round_still_runs_every_ten_minutes(setup):
    cog, bot, registry = setup
    await quiet_ticks(cog)
    assert await cog.tick(T0) is True
    assert await cog.tick(T0 + timedelta(minutes=9)) is False
    assert await cog.tick(T0 + timedelta(minutes=10)) is True


async def test_a_failing_quick_check_falls_back_to_the_ten_minute_round(setup):
    cog, bot, registry = setup
    await quiet_ticks(cog)
    registry.marker_fails = True
    assert await cog.tick(T0) is True
    registry.linked = [char()]
    assert await cog.tick(T0 + timedelta(minutes=1)) is False
    assert await cog.tick(T0 + timedelta(minutes=10)) is True
    assert len(bot.channel.sent) == 1


async def test_a_failed_round_is_retried_at_the_next_check(setup):
    cog, bot, registry = setup
    await quiet_ticks(cog)
    assert await cog.tick(T0) is True
    registry.linked = [char()]
    cog.sync = AsyncMock(side_effect=RuntimeError("boom"))
    with pytest.raises(RuntimeError):
        await cog.tick(T0 + timedelta(minutes=1))
    cog.sync = AsyncMock(return_value=None)
    assert await cog.tick(T0 + timedelta(minutes=2)) is True


async def test_pg_link_marker_returns_the_fingerprint():
    class Conn:
        async def fetchrow(self, sql):
            assert "player_id IS NOT NULL" in sql
            return (3, 17, 9, 0)

    class Acquire:
        async def __aenter__(self):
            return Conn()

        async def __aexit__(self, *exc):
            return False

    class Pool:
        def acquire(self):
            return Acquire()

    registry = PgRegistry("postgres://unused")
    registry._pool = Pool()
    assert await registry.link_marker() == (3, 17, 9, 0)


# ------------------------------------------- gleiche ID auf anderem Realm


async def test_a_char_of_another_realm_with_a_members_id_is_not_that_member():
    # Fall Nekaron/Fauliger (01.12.2026): IDs gelten nur je Realm.
    linked_rows = [
        (1, 3037999, ME, "Fauliger Schlabersack", 60, CRIMSON, "fauliger-schlabersack"),
        (2, 148801818, ME, "Narbash Maghrok", 22, CRIMSON, "narbash-maghrok"),
    ]
    member_rows = [
        (
            CRIMSON,
            3037999,
            "Nekaron Deringorian",
            60,
            4,
            "druid",
            "nekaron-deringorian",
            None,
            None,
            None,
        ),
        (
            CRIMSON,
            148801818,
            "Narbash Maghrok",
            22,
            7,
            "hunter",
            "narbash-maghrok",
            None,
            None,
            None,
        ),
    ]

    class Conn:
        def transaction(self, **kwargs):
            return Acquire(self)

        async def fetchval(self, sql):
            return 0  # Lotus Link noch ohne Rasse

        async def fetch(self, sql, *args):
            if "registry_api.characters" in sql:
                return linked_rows
            if "registry_api.guild_members" in sql:
                return member_rows
            return []

    class Acquire:
        def __init__(self, conn):
            self.conn = conn

        async def __aenter__(self):
            return self.conn

        async def __aexit__(self, *exc):
            return False

    class Pool:
        def acquire(self):
            return Acquire(Conn())

    registry = PgRegistry("postgres://unused")
    registry._pool = Pool()
    snapshot = await registry.snapshot([CRIMSON], 1)
    fauliger, narbash = snapshot.linked
    nekaron, narbash_member = snapshot.members
    assert nekaron.blizzard_id == 3037999
    assert fauliger.blizzard_id != nekaron.blizzard_id
    assert narbash.blizzard_id == narbash_member.blizzard_id == 148801818


def test_matching_ids_keep_ids_of_the_same_char():
    members = [(5, "Got Mad", "got-mad")]
    assert matching_ids(members, [(5, "Got Mad", "got-mad")]) == ([5], [5])
    # Ein anderer Slug-Stil allein trennt nichts, solange der Name passt.
    assert matching_ids(members, [(5, "Got Mad", "got%20mad")]) == ([5], [5])


def test_two_rosters_sharing_an_id_keep_their_chars_apart():
    members = [(5, "Got Mad", "got-mad"), (5, "Neu Ling", "neu-ling")]
    member_ids, linked_ids = matching_ids(
        members, [(5, "Neu Ling", "neu-ling"), (5, "Faul Sack", "faul-sack")]
    )
    assert member_ids[0] != member_ids[1] and min(member_ids) < 0
    assert linked_ids[0] == member_ids[1]
    assert linked_ids[1] not in member_ids


# ------------------------------------------------------------ kanäle je gilde

SILENT = "silent-lotus"


async def test_each_guild_posts_notices_and_pings_in_its_own_log_channel(world):
    cog, bot, registry, guild = world
    registry.loaded = {CRIMSON, SILENT}
    guild.add(ME)
    await cog.ping_if_due(T0)
    registry.linked = [char(1), char(2, guild=SILENT)]
    registry.members = [member(1, rank=4), member(2, rank=4, guild=SILENT)]
    await cog.sync(T0)

    silent = bot.log_of(SILENT)
    assert silent is not bot.channel
    assert any("Silent Lotus" in t and "Char2" in t for t in silent.sent)
    assert all("Silent Lotus" not in t for t in bot.channel.sent)
    assert any("Crimson Lotus" in t and "Char1" in t for t in bot.channel.sent)

    assert await cog.ping_if_due(T0 + forever.PING_INTERVAL) == 2
    ping = silent.sent[-1]
    silent_role = GUILDS_BY_SLUG[SILENT].role_id
    assert f"<@&{silent_role}>" in ping and f"/{silent.id}/" in ping


async def test_guild_departure_and_report_go_to_the_guild_channel(world):
    cog, bot, registry, guild = world
    registry.loaded = {CRIMSON, SILENT}
    registry.members = [
        member(1, rank=4, name="Rot"),
        member(2, rank=4, name="Leise", guild=SILENT),
    ]
    snapshot = await cog.sync(T0)
    await cog.post_report(snapshot, T0)
    silent = bot.log_of(SILENT)
    assert any("Leise" in t for t in silent.sent)
    assert all("Leise" not in t for t in bot.channel.sent)
    assert any("Rot" in t for t in bot.channel.sent)

    registry.members = [member(1, rank=4, name="Rot")] + [
        member(c, guild=SILENT) for c in range(3, 6)
    ]
    registry.members.append(member(6, guild=SILENT))
    await cog.sync(T0 + timedelta(minutes=10))
    assert any("Leise" in t for t in silent.sent[1:])


async def test_log_channels_lists_each_channel_once(setup):
    cog, bot, registry = setup
    channels = await cog.log_channels()
    assert channels[0] is bot.channel
    assert len(channels) == len({c.id for c in channels}) == 3


# ------------------------------------------------------------ /forever offen


async def test_open_claims_are_reposted_with_button_in_their_guild_channel(world):
    cog, bot, registry, guild = world
    registry.loaded = {CRIMSON, SILENT}
    registry.linked = [char(1), char(2), char(3, guild=SILENT)]
    registry.members = [member(1), member(2), member(3, guild=SILENT)]
    await cog.sync(T0)
    crimson, silent = bot.log_of(CRIMSON), bot.log_of(SILENT)
    first, second = crimson.messages[:2]
    await cog.store.mark_done(first.id, ME, T0.isoformat())

    result = await cog.repost_open(crimson.id)

    assert (result.reposted, result.stale) == (1, 0) and result.report >= 1
    assert second.deleted and not first.deleted
    new = crimson.messages[-1]
    assert new.content == second.content
    assert isinstance(crimson.kwargs[-1]["view"], forever.ClaimNoticeView)
    assert (await cog.store.notice(new.id))["label"] == "Char2"
    assert await cog.store.notice(second.id) is None
    assert len(silent.messages) == 1  # andere Gilde bleibt unberührt


async def test_a_claim_no_longer_linked_is_closed_instead_of_reposted(world):
    cog, bot, registry, guild = world
    registry.linked = [char(1)]
    registry.members = [member(1)]
    await cog.sync(T0)
    crimson = bot.log_of(CRIMSON)
    registry.linked = []
    await cog.sync(T0 + timedelta(minutes=10))
    sent = len(crimson.messages)

    result = await cog.repost_open(crimson.id)

    assert (result.reposted, result.stale) == (0, 1)
    assert len(crimson.messages) == sent + result.report
    assert crimson.messages[0].edits[-1]["view"] is None
    assert await cog.store.open_count(CRIMSON) == 0


async def test_a_deleted_notice_is_closed(world):
    cog, bot, registry, guild = world
    registry.linked = [char(1)]
    registry.members = [member(1)]
    await cog.sync(T0)
    crimson = bot.log_of(CRIMSON)
    crimson.messages[0].deleted = True
    result = await cog.repost_open(crimson.id)
    assert result.missing == 1 and await cog.store.open_count(CRIMSON) == 0


async def test_repost_outside_a_log_channel_does_nothing(setup):
    cog, bot, registry = setup
    assert await cog.repost_open(12345) is None


async def test_open_report_starts_with_the_guild_rank_report(world):
    cog, bot, registry, guild = world
    registry.members = [member(1, rank=4)]  # Member-Rang ohne Verbindung
    await cog.sync(T0)
    crimson = bot.log_of(CRIMSON)
    before = len(crimson.messages)
    result = await cog.repost_open(crimson.id)
    report = crimson.messages[before : before + result.report]
    assert report and "Char1" in report[-1].content


def test_repost_summary_counts_what_happened():
    from lotus_bot.cogs.forever.slash_commands import repost_text

    text = repost_text(forever.RepostResult(report=1, reposted=2, stale=1))
    assert "**2**" in text and "1" in text
    assert "Keine" in repost_text(forever.RepostResult(report=1))
