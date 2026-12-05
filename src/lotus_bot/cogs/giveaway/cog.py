"""Gewinnspiele der Forever-Gilden.

Gildenleitungen legen ein Gewinnspiel auf www.LotusGaming.de/gewinnspiel an. Den
persönlichen Link dorthin gibt ``/gewinnspiel`` (gilt 24 Stunden). Die Website
speichert nur eine Prüfsumme des Links; wer dahintersteht, weiß nur der Bot
(Tabelle ``sessions``). Alle ``TICK_SECONDS`` holt der Bot gespeicherte
Formulare ab, prüft sie selbst noch einmal, postet zum Start im Chat-Kanal der
Gilde mit Knopf „Teilnehmen“ und lost zum Ende die Gewinner aus.
"""

from __future__ import annotations

import asyncio
import hashlib
import random
import secrets
import time

import aiohttp
import discord
from discord.ext import commands

from lotus_bot.cogs.forever.logic import GUILDS_BY_SLUG
from lotus_bot.log_setup import get_logger
from lotus_bot.utils.managed_cog import ManagedTaskCog

from .logic import (
    CANCELLED,
    CHANNELS,
    COLORS,
    ENDED,
    KEEP_DAYS,
    REROLL_DAYS,
    RUNNING,
    SCHEDULED,
    Giveaway,
    Prize,
    draw,
    medal,
    prize_lines,
    result_text,
    winner_dm,
    winner_lines,
)
from .store import GiveawayStore

logger = get_logger(__name__)

FORM_URL = "https://www.lotusgaming.de/gewinnspiel"
# Ohne www: die Website leitet nur Seiten auf www um, die API nicht.
API_URL = "https://lotusgaming.de/api/gewinnspiel"
TICK_SECONDS = 20
LINK_SECONDS = 24 * 3600
MAX_OPEN_IN_MENU = 3
JOIN_ID = "giveaway:join"
NO_PINGS = discord.AllowedMentions.none()


def _cut(text: str, limit: int = 1024) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class WebsiteClient:
    """Spricht mit /api/gewinnspiel auf der Website (Bot-Token wie bei /api/voice)."""

    def __init__(self, token: str, url: str = API_URL) -> None:
        self.token = token
        self.url = url.rstrip("/")

    async def _call(
        self, method: str, path: str, payload: dict | None = None
    ) -> dict | None:
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.request(
                    method,
                    self.url + path,
                    json=payload,
                    headers={"Authorization": f"Bearer {self.token}"},
                ) as resp:
                    if resp.status != 200:
                        logger.warning(
                            "[GiveawayCog] Website %s %s: %s", method, path, resp.status
                        )
                        return None
                    return await resp.json()
        except Exception as exc:  # Netzwerkfehler dürfen den Bot nie stören
            logger.warning("[GiveawayCog] Website nicht erreichbar: %s", exc)
            return None

    async def open_session(
        self, hash_: str, guilds: list[str], items: list[dict], expires_ms: int
    ) -> bool:
        payload = {
            "hash": hash_,
            "guilds": guilds,
            "items": items,
            "expires": expires_ms,
        }
        return await self._call("POST", "/sitzung", payload) is not None

    async def requests(self) -> list[dict]:
        data = await self._call("GET", "/auftraege")
        return list((data or {}).get("items") or [])

    async def ack(self, ids: list[int]) -> bool:
        if not ids:
            return True
        return await self._call("POST", "/erledigt", {"ids": ids}) is not None


def item_json(g: Giveaway) -> dict:
    """Bearbeitbares Gewinnspiel für das Formular (Zeiten in Millisekunden)."""
    return {
        "id": g.id,
        "guild": g.guild_slug,
        "title": g.title,
        "text": g.text,
        "prizes": [{"name": p.name, "count": p.count} for p in g.prizes],
        "start": g.start_ts * 1000,
        "end": g.end_ts * 1000,
        "status": "running" if g.status == RUNNING else "scheduled",
    }


def parse_prizes(raw) -> list[Prize] | None:
    try:
        prizes = [Prize(str(p["name"])[:100], int(p["count"])) for p in raw]
    except (KeyError, TypeError, ValueError):
        return None
    if not 1 <= len(prizes) <= 20 or any(not p.name or p.count < 1 for p in prizes):
        return None
    if sum(p.count for p in prizes) > 50:
        return None
    return prizes


class GiveawayCog(ManagedTaskCog):
    def __init__(
        self,
        bot: commands.Bot,
        store: GiveawayStore,
        client: WebsiteClient | None,
        *,
        start_loop: bool = True,
        rng: random.Random | None = None,
    ) -> None:
        super().__init__()
        self.bot = bot
        self.store = store
        self.client = client
        self.rng = rng or random.SystemRandom()
        self._last_purge = 0
        if hasattr(bot, "add_view"):
            bot.add_view(JoinView(self))
        if start_loop:
            self.create_task(self._loop())

    async def cog_unload(self) -> None:
        super().cog_unload()
        await self.store.close()

    async def _loop(self) -> None:
        await self.bot.wait_until_ready()
        while True:
            try:
                await self.tick()
            except Exception:  # ein Fehler darf die Schleife nie beenden
                logger.exception("[GiveawayCog] Durchlauf fehlgeschlagen")
            await asyncio.sleep(TICK_SECONDS)

    async def tick(self, now: int | None = None) -> None:
        now = int(time.time()) if now is None else now
        if self.client is not None:
            await self.process_requests(now)
        for g in await self.store.due_to_start(now):
            await self.start(g, now)
        for g in await self.store.due_to_end(now):
            await self.finish(g, now)
        for g in await self.store.dirty():
            await self.refresh(g)
        if now - self._last_purge >= 3600:
            self._last_purge = now
            await self.store.purge(now - KEEP_DAYS * 86400, now)

    # ---------------------------------------------------------------- names

    def _forever(self):
        get_cog = getattr(self.bot, "get_cog", None)
        return get_cog("ForeverCog") if callable(get_cog) else None

    def name_of(self, user_id: int) -> str:
        """Erwähnung plus Nutzername, wie überall in Bot-Meldungen (ForeverCog.who)."""
        forever = self._forever()
        if forever is not None:
            return forever.who(user_id)
        return f"<@{user_id}>"

    def plain_name(self, user_id: int) -> str:
        forever = self._forever()
        known = getattr(forever, "_known_name", None)
        name = known(user_id) if callable(known) else None
        if not name:
            get_user = getattr(self.bot, "get_user", None)
            user = get_user(user_id) if callable(get_user) else None
            name = getattr(user, "name", None)
        return name or "der Gildenleitung"

    async def leader_guilds(self, user) -> list[str]:
        """Gilden, für die ``user`` Gewinnspiele anlegen darf.

        Admins (Server verwalten): alle. Sonst: Gildenrolle plus Sicht auf den
        Log-Kanal der Gilde, wie bei ``/forever spieler``."""
        permissions = getattr(user, "guild_permissions", None)
        if permissions is not None and permissions.manage_guild:
            return list(CHANNELS)
        forever = self._forever()
        if forever is None:
            return []
        role_ids = {r.id for r in getattr(user, "roles", [])}
        out = []
        for slug in CHANNELS:
            guild = GUILDS_BY_SLUG[slug]
            if guild.role_id not in role_ids:
                continue
            channel = await forever._channel(guild)
            try:
                if channel is not None and channel.permissions_for(user).view_channel:
                    out.append(slug)
            except (AttributeError, TypeError):
                continue
        return out

    # ------------------------------------------------------------- requests

    async def process_requests(self, now: int) -> None:
        items = await self.client.requests()
        done = []
        for item in items:
            try:
                await self.apply_request(item, now)
            except Exception:
                logger.exception("[GiveawayCog] Formular nicht verarbeitet")
            if isinstance(item.get("request"), int):
                done.append(item["request"])
        await self.client.ack(done)

    async def apply_request(self, req: dict, now: int) -> Giveaway | None:
        session = await self.store.session(str(req.get("session", "")), now)
        if session is None:
            logger.info("[GiveawayCog] Formular mit unbekanntem Link verworfen.")
            return None
        user_id, guilds = session
        existing = None
        if req.get("id"):
            existing = await self.store.get(str(req["id"]))
            if (
                existing is None
                or existing.guild_slug not in guilds
                or existing.status not in (SCHEDULED, RUNNING)
            ):
                return None
        if req.get("action") == "cancel":
            if existing is not None:
                await self.cancel(existing, user_id, now)
            return existing
        guild = req.get("guild")
        prizes = parse_prizes(req.get("prizes"))
        title = str(req.get("title") or "").strip()[:100]
        text = str(req.get("text") or "").strip()[:1500]
        try:
            end_ts = int(req["end"]) // 1000
            start_ts = now if req.get("start") is None else int(req["start"]) // 1000
        except (KeyError, TypeError, ValueError):
            return None
        start_ts = max(start_ts, now)
        if guild not in guilds or guild not in CHANNELS or not prizes or not title:
            return None
        if existing is not None and existing.guild_slug != guild:
            return None
        if end_ts <= start_ts and not (existing and existing.status == RUNNING):
            return None
        if end_ts <= now:
            return None
        if existing is not None:
            existing.title, existing.text, existing.prizes = title, text, prizes
            existing.end_ts = end_ts
            if existing.status == SCHEDULED:
                existing.start_ts = start_ts
            existing.dirty = existing.status == RUNNING
            await self.store.save(existing)
            await self.note(existing, user_id, "geändert")
            return existing
        g = Giveaway(
            id=secrets.token_hex(4),
            guild_slug=guild,
            channel_id=CHANNELS[guild],
            creator_id=user_id,
            title=title,
            text=text,
            prizes=prizes,
            start_ts=start_ts,
            end_ts=end_ts,
            created_ts=now,
        )
        await self.store.save(g)
        await self.note(g, user_id, "angelegt")
        return g

    async def note(self, g: Giveaway, user_id: int, verb: str) -> None:
        """Kurze Meldung im Log-Kanal der Gilde, damit die Leitung Bescheid weiß."""
        forever = self._forever()
        guild = GUILDS_BY_SLUG.get(g.guild_slug)
        if forever is None or guild is None:
            return
        channel = await forever._channel(guild)
        if channel is None:
            return
        when = (
            f" Start <t:{g.start_ts}:f>, Ende <t:{g.end_ts}:f>."
            if g.status == SCHEDULED
            else ""
        )
        try:
            await channel.send(
                f"{guild.tag} · 🎁 {self.name_of(user_id)} hat das Gewinnspiel "
                f"**{discord.utils.escape_markdown(g.title)}** {verb}.{when}",
                allowed_mentions=NO_PINGS,
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("[GiveawayCog] Log-Meldung nicht gesendet: %s", exc)

    # -------------------------------------------------------------- discord

    async def _channel(self, channel_id: int):
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                logger.warning("[GiveawayCog] Kanal %s fehlt: %s", channel_id, exc)
                return None
        return channel

    async def _message(self, g: Giveaway):
        if g.message_id is None:
            return None
        channel = await self._channel(g.channel_id)
        if channel is None:
            return None
        return channel.get_partial_message(g.message_id)

    def embed(
        self, g: Giveaway, count: int, winners: dict[int, int] | None = None
    ) -> discord.Embed:
        title = f"🎁 {g.title}"
        if g.status == ENDED:
            title += " · beendet"
        elif g.status == CANCELLED:
            title += " · abgesagt"
        e = discord.Embed(
            title=_cut(title, 256),
            description=_cut(g.text, 4000) or None,
            color=COLORS.get(g.guild_slug, 0xF2C14E),
        )
        if g.status == ENDED:
            e.add_field(
                name="Gewinner",
                value=_cut(winner_lines(g, winners or {}, self.name_of))
                or "Niemand hat teilgenommen.",
                inline=False,
            )
        else:
            e.add_field(name="Preise", value=_cut(prize_lines(g.prizes)), inline=False)
        if g.status in (SCHEDULED, RUNNING):
            e.add_field(name="Ende", value=f"<t:{g.end_ts}:f> (<t:{g.end_ts}:R>)")
        if g.status != CANCELLED:
            e.add_field(name="Teilnehmer", value=str(count))
        e.add_field(name="Von", value=self.name_of(g.creator_id))
        return e

    async def start(self, g: Giveaway, now: int) -> bool:
        channel = await self._channel(g.channel_id)
        if channel is None:
            return False
        guild = GUILDS_BY_SLUG[g.guild_slug]
        g.status = RUNNING
        try:
            msg = await channel.send(
                f"<@&{guild.role_id}> Neues Gewinnspiel! "
                "Klick auf **Teilnehmen**, um mitzumachen.",
                embed=self.embed(g, 0),
                view=JoinView(self),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=False, roles=[discord.Object(guild.role_id)]
                ),
            )
        except (discord.Forbidden, discord.HTTPException) as exc:
            g.status = SCHEDULED
            logger.warning("[GiveawayCog] Gewinnspiel nicht gepostet: %s", exc)
            return False
        g.message_id = msg.id
        g.start_ts = min(g.start_ts, now)
        await self.store.save(g)
        return True

    async def refresh(self, g: Giveaway) -> None:
        """Post neu zeichnen (Teilnehmerzahl, geänderte Angaben)."""
        g.dirty = False
        await self.store.save(g)
        msg = await self._message(g)
        if msg is None:
            return
        count = await self.store.participant_count(g.id)
        winners = await self.store.winners(g.id) if g.status == ENDED else None
        view = JoinView(self) if g.status == RUNNING else None
        try:
            await msg.edit(embed=self.embed(g, count, winners), view=view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("[GiveawayCog] Post nicht aktualisiert: %s", exc)

    async def finish(self, g: Giveaway, now: int) -> dict[int, int]:
        """Lost aus, schließt den Post und nennt die Gewinner im Kanal."""
        participants = await self.store.participants(g.id)
        picks = draw(participants, len(g.places), rng=self.rng)
        winners = {place: user for (place, _), user in zip(g.places, picks)}
        await self.store.set_winners(g.id, winners, now)
        g.status, g.ended_ts, g.end_ts = ENDED, now, min(g.end_ts, now)
        await self.store.save(g)
        await self.refresh(g)
        msg = await self._message(g)
        text = result_text(g, winners, self.name_of)
        mentions = discord.AllowedMentions(
            everyone=False,
            roles=False,
            users=[discord.Object(u) for u in winners.values()],
        )
        try:
            if msg is not None:
                await msg.reply(text, allowed_mentions=mentions)
            else:
                channel = await self._channel(g.channel_id)
                if channel is not None:
                    await channel.send(text, allowed_mentions=mentions)
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("[GiveawayCog] Gewinner nicht gepostet: %s", exc)
        prizes = dict(g.places)
        for place, user in winners.items():
            await self._dm(
                user, winner_dm(g, place, prizes[place], self.plain_name(g.creator_id))
            )
        return winners

    async def _dm(self, user_id: int, text: str) -> None:
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            await user.send(text)
        except Exception as exc:  # DMs können geschlossen sein
            logger.info("[GiveawayCog] DM an %s nicht möglich: %s", user_id, exc)

    async def draw_now(self, g: Giveaway, now: int) -> dict[int, int]:
        return await self.finish(g, now)

    async def cancel(self, g: Giveaway, user_id: int, now: int) -> None:
        g.status, g.ended_ts = CANCELLED, now
        await self.store.save(g)
        msg = await self._message(g)
        if msg is not None:
            try:
                await msg.edit(embed=self.embed(g, 0), view=None)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                logger.warning("[GiveawayCog] Absage nicht eingetragen: %s", exc)
        await self.note(g, user_id, "abgesagt")

    async def reroll(self, g: Giveaway, place: int, now: int) -> str:
        """Zieht für einen Platz neu. Wer schon einmal gezogen wurde, ist raus."""
        prizes = dict(g.places)
        if g.status != ENDED or place not in prizes:
            return "Diesen Platz gibt es nicht (mehr)."
        participants = await self.store.participants(g.id)
        picks = draw(participants, 1, await self.store.ever_won(g.id), rng=self.rng)
        if not picks:
            return "Es gibt keine weiteren Teilnehmer, die noch nicht gezogen wurden."
        new = picks[0]
        old = (await self.store.winners(g.id)).get(place)
        await self.store.replace_winner(g.id, place, new, now)
        await self.refresh(g)
        text = (
            f"🔁 {medal(place)} **Platz {place}** bei **{discord.utils.escape_markdown(g.title)}** "
            f"wurde neu gezogen: {self.name_of(new)} gewinnt {prizes[place]}."
        )
        if old is not None:
            text += f" (vorher {self.name_of(old)})"
        msg = await self._message(g)
        mentions = discord.AllowedMentions(
            everyone=False, roles=False, users=[discord.Object(new)]
        )
        try:
            if msg is not None:
                await msg.reply(text, allowed_mentions=mentions)
        except (discord.Forbidden, discord.HTTPException) as exc:
            logger.warning("[GiveawayCog] Nachziehen nicht gepostet: %s", exc)
        await self._dm(
            new, winner_dm(g, place, prizes[place], self.plain_name(g.creator_id))
        )
        return f"Neu gezogen: Platz {place} geht an {self.plain_name(new)}."

    # ---------------------------------------------------------- interactions

    async def on_join(self, interaction: discord.Interaction) -> None:
        g = await self.store.by_message(interaction.message.id)
        now = int(time.time())
        if g is None or g.status != RUNNING or now >= g.end_ts:
            await interaction.response.send_message(
                "Dieses Gewinnspiel ist vorbei.", ephemeral=True
            )
            return
        joined = await self.store.toggle(g.id, interaction.user.id, now)
        if joined:
            text = (
                f"✅ Du bist dabei bei **{discord.utils.escape_markdown(g.title)}**. "
                f"Ausgelost wird <t:{g.end_ts}:R>.\n"
                "Klick noch einmal auf Teilnehmen, um dich abzumelden."
            )
        else:
            text = "Du bist abgemeldet. Mit einem Klick auf Teilnehmen bist du wieder dabei."
        await interaction.response.send_message(text, ephemeral=True)

    async def open_link(self, interaction: discord.Interaction) -> None:
        """/gewinnspiel: persönlicher Link, laufende Gewinnspiele, Nachziehen."""
        await interaction.response.defer(ephemeral=True, thinking=True)
        guilds = await self.leader_guilds(interaction.user)
        if not guilds:
            await interaction.followup.send(
                "🚫 Gewinnspiele können nur Gildenleitungen anlegen.", ephemeral=True
            )
            return
        if self.client is None:
            await interaction.followup.send(
                "Die Verbindung zur Website ist gerade nicht eingerichtet.",
                ephemeral=True,
            )
            return
        now = int(time.time())
        token = secrets.token_urlsafe(24)
        hash_ = hashlib.sha256(token.encode()).hexdigest()
        open_ = await self.store.open_in(guilds)
        expires = now + LINK_SECONDS
        if not await self.client.open_session(
            hash_, guilds, [item_json(g) for g in open_[:25]], expires * 1000
        ):
            await interaction.followup.send(
                "Die Website ist gerade nicht erreichbar. Bitte gleich noch einmal versuchen.",
                ephemeral=True,
            )
            return
        await self.store.save_session(hash_, interaction.user.id, guilds, expires)
        ended = await self.store.ended_in(guilds, now - REROLL_DAYS * 86400)
        rerolls = []
        for g in ended:
            winners = await self.store.winners(g.id)
            for place, _prize in g.places:
                if len(rerolls) >= 25:
                    break
                who = self.plain_name(winners[place]) if place in winners else "frei"
                rerolls.append((g, place, who))
        view = ManageView(self, token, open_[:MAX_OPEN_IN_MENU], rerolls)
        lines = [
            "🎁 **Dein persönlicher Link zum Gewinnspiel-Formular** "
            "(24 Std. gültig, bitte nicht weitergeben).",
        ]
        if open_:
            lines.append("\n**Geplant oder laufend:**")
            for g in open_:
                state = (
                    f"startet <t:{g.start_ts}:R>"
                    if g.status == SCHEDULED
                    else f"endet <t:{g.end_ts}:R>"
                )
                lines.append(
                    f"• {GUILDS_BY_SLUG[g.guild_slug].icon} {g.title} · {state}"
                )
            if len(open_) > MAX_OPEN_IN_MENU:
                lines.append(
                    "Weitere bearbeitest du im Formular unter „Was möchtest du tun?“."
                )
        if rerolls:
            lines.append(
                "\nMeldet sich ein Gewinner nicht, kannst du unten einen Platz neu ziehen."
            )
        await interaction.followup.send("\n".join(lines), view=view, ephemeral=True)


class JoinView(discord.ui.View):
    """Knopf unter jedem Gewinnspiel (bleibt nach Neustarts gültig)."""

    def __init__(self, cog: GiveawayCog) -> None:
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Teilnehmen",
        emoji="🎉",
        style=discord.ButtonStyle.success,
        custom_id=JOIN_ID,
    )
    async def join(self, interaction: discord.Interaction, _button) -> None:
        await self.cog.on_join(interaction)


class DrawNowButton(discord.ui.Button):
    """Vorzeitig auslosen, mit zweitem Klick zur Sicherheit."""

    def __init__(self, cog: GiveawayCog, g: Giveaway, row: int) -> None:
        super().__init__(
            label="Jetzt auslosen",
            emoji="🎲",
            style=discord.ButtonStyle.secondary,
            row=row,
        )
        self.cog, self.giveaway_id, self.armed = cog, g.id, False

    async def callback(self, interaction: discord.Interaction) -> None:
        if not self.armed:
            self.armed = True
            self.label, self.style = (
                "Sicher? Nochmal klicken",
                discord.ButtonStyle.danger,
            )
            await interaction.response.edit_message(view=self.view)
            return
        g = await self.cog.store.get(self.giveaway_id)
        guilds = await self.cog.leader_guilds(interaction.user)
        if g is None or g.status != RUNNING or g.guild_slug not in guilds:
            await interaction.response.send_message(
                "Das geht hier nicht mehr (schon beendet oder noch nicht gestartet).",
                ephemeral=True,
            )
            return
        self.disabled, self.label = True, "Ausgelost"
        await interaction.response.edit_message(view=self.view)
        await self.cog.draw_now(g, int(time.time()))


class RerollSelect(discord.ui.Select):
    def __init__(
        self, cog: GiveawayCog, rerolls: list[tuple[Giveaway, int, str]]
    ) -> None:
        options = [
            discord.SelectOption(
                label=_cut(f"{g.title} · Platz {place}", 100),
                description=_cut(f"bisher: {who}", 100),
                value=f"{g.id}:{place}",
            )
            for g, place, who in rerolls
        ]
        super().__init__(placeholder="🔁 Platz neu ziehen …", options=options, row=4)
        self.cog = cog

    async def callback(self, interaction: discord.Interaction) -> None:
        gid, _, place = self.values[0].partition(":")
        g = await self.cog.store.get(gid)
        guilds = await self.cog.leader_guilds(interaction.user)
        if g is None or g.guild_slug not in guilds:
            await interaction.response.send_message(
                "Das geht nicht mehr.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        text = await self.cog.reroll(g, int(place), int(time.time()))
        await interaction.followup.send(text, ephemeral=True)


class ManageView(discord.ui.View):
    def __init__(
        self,
        cog: GiveawayCog,
        token: str,
        open_: list[Giveaway],
        rerolls: list[tuple[Giveaway, int, str]],
    ) -> None:
        super().__init__(timeout=15 * 60)
        self.add_item(
            discord.ui.Button(
                label="Neues Gewinnspiel", emoji="🎁", url=f"{FORM_URL}#{token}", row=0
            )
        )
        for row, g in enumerate(open_, start=1):
            self.add_item(
                discord.ui.Button(
                    label=_cut(f"Bearbeiten: {g.title}", 80),
                    emoji="✏️",
                    url=f"{FORM_URL}#{token}.{g.id}",
                    row=row,
                )
            )
            if g.status == RUNNING:
                self.add_item(DrawNowButton(cog, g, row))
        if rerolls:
            self.add_item(RerollSelect(cog, rerolls))
