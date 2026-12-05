import random
from types import SimpleNamespace

import discord
import pytest

from lotus_bot.cogs.forever.logic import GUILDS_BY_SLUG
from lotus_bot.cogs.giveaway import logic
from lotus_bot.cogs.giveaway.cog import GiveawayCog, ManageView, item_json
from lotus_bot.cogs.giveaway.logic import (
    CANCELLED,
    CHANNELS,
    ENDED,
    RUNNING,
    SCHEDULED,
    Prize,
)
from lotus_bot.cogs.giveaway.store import GiveawayStore

NOW = 1_800_000_000
GOLDEN = "golden-lotus"


# ------------------------------------------------------------------ logic


def test_places_follow_prize_order_and_counts():
    prizes = [Prize("Reittier", 1), Prize("Tasche", 4)]
    assert logic.places(prizes) == [
        (1, "Reittier"),
        (2, "Tasche"),
        (3, "Tasche"),
        (4, "Tasche"),
        (5, "Tasche"),
    ]


def test_draw_picks_distinct_participants_and_skips_excluded():
    rng = random.Random(1)
    picks = logic.draw(range(1, 11), 4, exclude={3, 4}, rng=rng)
    assert len(picks) == 4 == len(set(picks))
    assert not {3, 4} & set(picks)


def test_draw_with_fewer_participants_leaves_places_empty():
    assert sorted(logic.draw([7, 8], 5, rng=random.Random(0))) == [7, 8]
    assert logic.draw([], 3) == []


def test_winner_lines_mark_unfilled_places():
    g = make(prizes=[Prize("A", 1), Prize("B", 3)])
    text = logic.winner_lines(g, {1: 11, 2: 12}, lambda u: f"<@{u}>")
    assert "<@11>" in text and "<@12>" in text
    assert "Platz 3–4" in text


# ------------------------------------------------------------------ fakes


def make(**kw):
    base = dict(
        id="g1",
        guild_slug=GOLDEN,
        channel_id=CHANNELS[GOLDEN],
        creator_id=500,
        title="Taschen",
        text="",
        prizes=[Prize("Tasche", 2)],
        start_ts=NOW,
        end_ts=NOW + 3600,
        created_ts=NOW,
    )
    base.update(kw)
    return logic.Giveaway(**base)


class FakeMessage:
    def __init__(self, mid, channel):
        self.id = mid
        self.channel = channel
        self.edits = []
        self.replies = []

    async def edit(self, **kw):
        self.edits.append(kw)

    async def reply(self, content, **kw):
        self.replies.append((content, kw))


class FakeChannel:
    def __init__(self, cid):
        self.id = cid
        self.sent = []
        self.messages = {}

    async def send(self, content=None, **kw):
        msg = FakeMessage(len(self.messages) + 1000 + self.id % 1000, self)
        self.messages[msg.id] = msg
        self.sent.append((content, kw))
        return msg

    def get_partial_message(self, mid):
        return self.messages[mid]

    def permissions_for(self, user):
        return SimpleNamespace(view_channel=user.id in self.viewers)


class FakeForever:
    def __init__(self, log):
        self.log = log

    def who(self, uid):
        return f"<@{uid}> (u{uid})"

    def _known_name(self, uid):
        return f"u{uid}"

    async def _channel(self, guild):
        return self.log


class FakeUser:
    def __init__(self, uid):
        self.id = uid
        self.dms = []

    async def send(self, text):
        self.dms.append(text)


class FakeBot:
    def __init__(self):
        self.channels = {cid: FakeChannel(cid) for cid in CHANNELS.values()}
        self.log = FakeChannel(1)
        self.log.viewers = {700}
        self.forever = FakeForever(self.log)
        self.users = {}
        self.views = []

    def add_view(self, view):
        self.views.append(view)

    def get_cog(self, name):
        return self.forever if name == "ForeverCog" else None

    def get_channel(self, cid):
        return self.channels.get(cid)

    def get_user(self, uid):
        return self.users.setdefault(uid, FakeUser(uid))


class FakeClient:
    def __init__(self, items=()):
        self.items = list(items)
        self.acked = []
        self.sessions = []

    async def requests(self):
        return self.items

    async def ack(self, ids):
        self.acked.extend(ids)
        self.items = []
        return True

    async def open_session(self, *args):
        self.sessions.append(args)
        return True


@pytest.fixture
async def env(tmp_path):
    store = GiveawayStore(str(tmp_path / "g.db"))
    bot = FakeBot()
    client = FakeClient()
    cog = GiveawayCog(bot, store, client, start_loop=False, rng=random.Random(5))
    yield SimpleNamespace(store=store, bot=bot, client=client, cog=cog)
    await store.close()


def form(**kw):
    base = {
        "request": 1,
        "session": "h1",
        "action": "save",
        "id": None,
        "guild": GOLDEN,
        "title": "Vier Taschen",
        "text": "Viel Glück",
        "start": None,
        "end": (NOW + 3600) * 1000,
        "prizes": [{"name": "Reittier", "count": 1}, {"name": "Tasche", "count": 3}],
    }
    base.update(kw)
    return base


# ------------------------------------------------------------------ flow


async def test_form_creates_giveaway_posts_with_role_ping_and_acks(env):
    await env.store.save_session("h1", 500, [GOLDEN], NOW + 3600)
    env.client.items = [form()]
    await env.cog.tick(NOW)
    assert env.client.acked == [1]
    channel = env.bot.channels[CHANNELS[GOLDEN]]
    content, kw = channel.sent[0]
    role = GUILDS_BY_SLUG[GOLDEN].role_id
    assert f"<@&{role}>" in content
    assert [r.id for r in kw["allowed_mentions"].roles] == [role]
    (g,) = await env.store.open_in([GOLDEN])
    assert g.status == RUNNING and g.creator_id == 500
    assert [p.count for p in g.prizes] == [1, 3]
    # Leitung bekommt eine Notiz im Log-Kanal
    assert "angelegt" in env.bot.log.sent[0][0]


async def test_form_for_foreign_guild_or_unknown_link_is_dropped(env):
    await env.store.save_session("h1", 500, [GOLDEN], NOW + 3600)
    env.client.items = [
        form(guild="crimson-lotus"),
        form(request=2, session="unbekannt"),
    ]
    await env.cog.tick(NOW)
    assert env.client.acked == [1, 2]
    assert await env.store.open_in(list(CHANNELS)) == []


async def test_later_start_waits_until_start_time(env):
    await env.store.save_session("h1", 500, [GOLDEN], NOW + 3600)
    env.client.items = [form(start=(NOW + 600) * 1000)]
    await env.cog.tick(NOW)
    (g,) = await env.store.open_in([GOLDEN])
    assert g.status == SCHEDULED
    assert env.bot.channels[CHANNELS[GOLDEN]].sent == []
    await env.cog.tick(NOW + 600)
    assert (await env.store.get(g.id)).status == RUNNING


async def test_join_toggles_and_end_draws_each_winner_once_in_place_order(env):
    g = make(prizes=[Prize("Reittier", 1), Prize("Tasche", 2)])
    await env.store.save(g)
    await env.cog.start(g, NOW)
    for uid in (1, 2, 3, 4):
        await env.store.toggle(g.id, uid, NOW)
    assert await env.store.toggle(g.id, 4, NOW) is False  # zweiter Klick = abgemeldet
    winners = await env.cog.finish(await env.store.get(g.id), NOW + 3600)
    assert sorted(winners) == [1, 2, 3]
    assert len(set(winners.values())) == 3 and 4 not in winners.values()
    msg = env.bot.channels[g.channel_id].messages[g.message_id]
    text, kw = msg.replies[0]
    assert {u.id for u in kw["allowed_mentions"].users} == set(winners.values())
    assert msg.edits[-1]["view"] is None  # Knopf weg
    assert (await env.store.get(g.id)).status == ENDED
    assert all(env.bot.users[u].dms for u in winners.values())


async def test_fewer_participants_than_places(env):
    g = make(prizes=[Prize("Tasche", 4)])
    await env.store.save(g)
    await env.cog.start(g, NOW)
    await env.store.toggle(g.id, 9, NOW)
    await env.cog.tick(NOW + 3600)
    assert await env.store.winners(g.id) == {1: 9}


async def test_reroll_never_picks_a_previous_winner(env):
    g = make(prizes=[Prize("Tasche", 2)])
    await env.store.save(g)
    await env.cog.start(g, NOW)
    for uid in (1, 2, 3):
        await env.store.toggle(g.id, uid, NOW)
    first = await env.cog.finish(await env.store.get(g.id), NOW + 3600)
    g = await env.store.get(g.id)
    await env.cog.reroll(g, 1, NOW + 4000)
    after = await env.store.winners(g.id)
    assert after[1] not in first.values()
    assert after[2] == first[2]
    # Alle drei schon gezogen: kein weiterer Kandidat
    text = await env.cog.reroll(g, 2, NOW + 4100)
    assert (await env.store.winners(g.id))[2] == first[2]
    assert "keine weiteren" in text.lower()


async def test_edit_running_giveaway_keeps_guild_and_redraws_post(env):
    await env.store.save_session("h1", 700, [GOLDEN], NOW + 3600)
    g = make()
    await env.store.save(g)
    await env.cog.start(g, NOW)
    env.client.items = [
        form(
            id=g.id,
            title="Neu",
            end=(NOW + 7200) * 1000,
            prizes=[{"name": "X", "count": 1}],
        )
    ]
    await env.cog.tick(NOW + 10)
    g2 = await env.store.get(g.id)
    assert g2.title == "Neu" and g2.end_ts == NOW + 7200 and g2.creator_id == 500
    msg = env.bot.channels[g.channel_id].messages[g.message_id]
    assert msg.edits  # Post neu gezeichnet


async def test_cancel_via_form(env):
    await env.store.save_session("h1", 500, [GOLDEN], NOW + 3600)
    g = make()
    await env.store.save(g)
    await env.cog.start(g, NOW)
    env.client.items = [{"request": 5, "session": "h1", "action": "cancel", "id": g.id}]
    await env.cog.tick(NOW + 10)
    assert (await env.store.get(g.id)).status == CANCELLED
    msg = env.bot.channels[g.channel_id].messages[g.message_id]
    assert msg.edits[-1]["view"] is None


async def test_leader_guilds_need_role_and_log_channel(env):
    golden_role = GUILDS_BY_SLUG[GOLDEN].role_id
    perms = SimpleNamespace(manage_guild=False)
    leader = SimpleNamespace(
        id=700, roles=[SimpleNamespace(id=golden_role)], guild_permissions=perms
    )
    member = SimpleNamespace(
        id=701, roles=[SimpleNamespace(id=golden_role)], guild_permissions=perms
    )
    admin = SimpleNamespace(
        id=1, roles=[], guild_permissions=SimpleNamespace(manage_guild=True)
    )
    assert await env.cog.leader_guilds(leader) == [GOLDEN]
    assert await env.cog.leader_guilds(member) == []
    assert set(await env.cog.leader_guilds(admin)) == set(CHANNELS)


async def test_purge_removes_old_participants(env):
    g = make()
    await env.store.save(g)
    await env.cog.start(g, NOW)
    await env.store.toggle(g.id, 1, NOW)
    await env.cog.finish(await env.store.get(g.id), NOW + 3600)
    assert await env.store.purge(NOW + 3600 + 1, NOW + 3600 + 1) == 1
    assert await env.store.participants(g.id) == []
    assert await env.store.get(g.id) is None


async def test_session_expires_after_grace(env):
    await env.store.save_session("h1", 5, [GOLDEN], NOW)
    assert await env.store.session("h1", NOW + 3600) == (5, [GOLDEN])
    assert await env.store.session("h1", NOW + 3 * 86400) is None


async def test_manage_view_links_carry_token_and_id(env):
    g = make(status=RUNNING)
    view = ManageView(env.cog, "TOKEN", [g], [(g, 1, "u1")])
    urls = [i.url for i in view.children if isinstance(i, discord.ui.Button) and i.url]
    assert urls == [
        "https://www.lotusgaming.de/gewinnspiel#TOKEN",
        "https://www.lotusgaming.de/gewinnspiel#TOKEN.g1",
    ]
    assert item_json(g)["end"] == g.end_ts * 1000
