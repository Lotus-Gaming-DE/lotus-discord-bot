"""Gewinnspiele der Forever-Gilden (Formular auf www.LotusGaming.de, Post im Gildenkanal)."""

from __future__ import annotations

import os

import discord
from discord import app_commands
from discord.ext import commands

from lotus_bot.log_setup import get_logger

from .cog import API_URL, GiveawayCog, WebsiteClient
from .store import GiveawayStore

logger = get_logger(__name__)


@app_commands.command(
    name="gewinnspiel",
    description="Gewinnspiel für deine Gilde anlegen oder bearbeiten (nur Gildenleitungen)",
)
async def gewinnspiel(interaction: discord.Interaction) -> None:
    cog = interaction.client.get_cog("GiveawayCog")
    if cog is None:
        await interaction.response.send_message(
            "Gewinnspiele sind gerade nicht verfügbar.", ephemeral=True
        )
        return
    await cog.open_link(interaction)


async def setup(bot: commands.Bot) -> None:
    token = os.getenv("WEBSITE_VOICE_TOKEN")
    client = None
    if token:
        client = WebsiteClient(token, os.getenv("WEBSITE_GIVEAWAY_URL", API_URL))
    else:
        logger.info(
            "[GiveawayCog] WEBSITE_VOICE_TOKEN fehlt, keine neuen Gewinnspiele."
        )
    path = os.getenv("GIVEAWAY_DB_PATH", "data/pers/giveaway/giveaway.db")
    await bot.add_cog(GiveawayCog(bot, GiveawayStore(path), client))
    bot.tree.add_command(gewinnspiel, guild=bot.main_guild)
    logger.info("[GiveawayCog] Cog registriert.")


__all__ = ["GiveawayCog", "setup"]
