"""Symbole für Klasse, Rasse und Geschlecht als Emojis der Bot-Anwendung.

Anwendungs-Emojis brauchen keinen Platz in der Emoji-Liste des Servers. Die
Bilder liegen in ``data/forever/emojis/`` (Klassen aus lotus-link, Rassen je Geschlecht).
Fehlt eines bei Discord, lädt der Bot es beim Start hoch.
"""

from __future__ import annotations

from pathlib import Path

import discord

from lotus_bot.log_setup import get_logger

logger = get_logger(__name__)

FOLDER = Path("data/forever/emojis")


def bundled_images(folder: Path = FOLDER) -> dict[str, bytes]:
    """Bilder nach Schlüssel (Dateiname ohne Endung)."""
    if not folder.is_dir():
        return {}
    return {
        path.stem: path.read_bytes()
        for path in sorted(folder.iterdir())
        if path.suffix in (".png", ".jpg")
    }


async def sync_emojis(client, images: dict[str, bytes]) -> dict[str, str]:
    """Schlüssel → Emoji-Text. Ein Fehler kostet nur das Symbol, nie den Bericht."""
    fetch = getattr(client, "fetch_application_emojis", None)
    if fetch is None:
        return {}
    try:
        existing = {e.name: e for e in await fetch()}
    except discord.HTTPException as exc:
        logger.warning("[ForeverCog] Emojis nicht geladen: %s", exc)
        return {}
    for key, image in images.items():
        if key in existing:
            continue
        try:
            existing[key] = await client.create_application_emoji(name=key, image=image)
        except discord.HTTPException as exc:
            logger.warning("[ForeverCog] Emoji %s nicht angelegt: %s", key, exc)
    return {name: str(emoji) for name, emoji in existing.items()}
