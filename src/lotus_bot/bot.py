import os
import json
from pathlib import Path
import datetime

import discord
from discord.ext import commands
from dotenv import load_dotenv

from lotus_bot.log_setup import setup_logging, get_logger
from lotus_bot.cogs.quiz.question_state import QuestionStateManager
from lotus_bot.cogs.quiz.question_generator import QuestionGenerator
from lotus_bot.cogs.quiz.quiz_config import QuizAreaConfig
from lotus_bot.cogs.quiz.area_providers.wow_validation import assert_valid_wow_data
from lotus_bot.cogs.wcr.utils import load_wcr_data

# Lade Umgebungsvariablen
load_dotenv()

# Logging-Konfiguration
log_level = os.getenv("LOG_LEVEL", "INFO")
setup_logging(log_level)
logger = get_logger("bot")

# Discord-Intents
intents = discord.Intents.default()
intents.message_content = True
intents.guilds = True
# Required so the WoW cog can enumerate every holder of the bot-managed guild
# role and strip it from members without a verified char claim. This is a
# PRIVILEGED intent — it must ALSO be enabled in the Discord Developer Portal
# (Bot → Privileged Gateway Intents → Server Members Intent), otherwise the
# bot fails to log in.
intents.members = True

QUIZ_CONFIG_PATH = "data/pers/quiz/areas.json"
QUESTION_STATE_PATH = "data/pers/quiz/question_state.json"
WOW_DATA_PATH = Path("data/wow/classic_hc")


def load_json(path: str | Path) -> dict:
    """Read a JSON file and return its content as ``dict``.

    Parameters
    ----------
    path:
        Path to the JSON file.
    """
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_wow_data(base_path: str | Path = WOW_DATA_PATH) -> dict:
    """Load curated WoW Classic Hardcore quiz data from JSON files."""
    base = Path(base_path)
    data = {}
    if not base.exists():
        logger.warning(f"[bot] WoW data directory not found: {base}")
        return data

    for file in base.glob("*.json"):
        try:
            data[file.stem] = load_json(file)
        except Exception as e:
            logger.error(f"[bot] Error loading WoW data file {file}: {e}")
    if data:
        assert_valid_wow_data(data)
    return data


def load_quiz_config(bot: commands.Bot):
    """Lädt Quiz-Areas aus ``QUIZ_CONFIG_PATH`` und bereitet sie vor."""
    bot.quiz_data = {}

    cfg_file = Path(QUIZ_CONFIG_PATH)
    if not cfg_file.exists():
        logger.warning(f"[bot] Quiz configuration file not found: {cfg_file}")
        areas = {}
    else:
        try:
            with open(cfg_file, "r", encoding="utf-8") as f:
                areas = json.load(f)
        except Exception as e:
            logger.error(f"[bot] Error loading quiz configuration: {e}")
            areas = {}

    if bot.data.get("wow") and "wow" not in areas:
        areas["wow"] = {
            "channel_id": None,
            "window_timer": 30,
            "language": "de",
            "active": False,
            "activity_threshold": 10,
        }

    state = QuestionStateManager(QUESTION_STATE_PATH)

    for area, cfg in areas.items():
        time_window = datetime.timedelta(minutes=cfg.get("window_timer", 15))
        answer_duration = datetime.timedelta(minutes=cfg.get("answer_timer", 5))
        language = cfg.get("language", "de")

        dynamic_providers = {}
        # Each area may define a ``get_provider`` function to generate
        # additional questions at runtime. Import it dynamically if present.
        try:
            module = __import__(
                f"lotus_bot.cogs.quiz.area_providers.{area}",
                fromlist=["get_provider"],
            )
            dynamic_providers[area] = module.get_provider(bot, language=language)
        except Exception as e:
            logger.info(f"[bot] No dynamic provider for '{area}': {e}")

        generator = QuestionGenerator(
            bot.data.get("quiz", {}).get("questions", {}),
            state_manager=state,
            dynamic_providers=dynamic_providers,
        )

        bot.quiz_data[area] = QuizAreaConfig(
            channel_id=cfg.get("channel_id"),
            time_window=time_window,
            answer_duration=answer_duration,
            language=language,
            active=cfg.get("active", False),
            activity_threshold=cfg.get("activity_threshold", 10),
            question_state=state,
            question_generator=generator,
        )

    logger.info(f"[bot] Quiz configuration loaded: {list(bot.quiz_data.keys())}")

    if hasattr(bot, "quiz_cog") and hasattr(bot.quiz_cog, "tracker"):
        bot.quiz_cog.tracker.update_mapping()


class MyBot(commands.Bot):
    def __init__(self) -> None:
        """Initialize the bot with intents and default attributes."""
        super().__init__(
            command_prefix="§",  # Wird nicht genutzt, Pflichtfeld
            intents=intents,
            sync_commands=False,
        )
        guild_id = os.getenv("server_id")
        if not guild_id:
            logger.error("Environment variable 'server_id' is not set.")
            exit(1)
        self.main_guild_id = int(guild_id)
        self.main_guild = discord.Object(id=self.main_guild_id)
        self.data = {}
        # Provide a default attribute so cogs relying on ``quiz_data`` don't fail
        # if no configuration was loaded yet.
        self.quiz_data = {}

    async def setup_hook(self) -> None:
        """Set up data and register all cogs and slash commands."""
        # Entferne eventuelle globale Kommandos und sync sie leer
        self.tree.clear_commands(guild=None)
        await self.tree.sync()
        # Commands für die Guild leeren, um Ghost-Einträge zu vermeiden
        self.tree.clear_commands(guild=self.main_guild)

        # Quiz-Fragen in allen Sprachen laden
        quiz_questions = {}
        quiz_languages = []
        quiz_dir = Path("data/quiz")
        for f in quiz_dir.glob("questions_*.json"):
            lang = f.stem.split("_")[1]
            quiz_questions[lang] = load_json(f)
            quiz_languages.append(lang)

        # Vorlagen für dynamische Fragen laden
        quiz_templates = {}
        templates_dir = quiz_dir / "templates"
        if templates_dir.exists():
            for f in templates_dir.glob("*.json"):
                quiz_templates[f.stem] = load_json(f)

        # WCR-Daten zentral laden
        wcr_data = await load_wcr_data()

        # Kuratierte WoW Classic Hardcore Daten laden
        wow_data = load_wow_data()

        # Champion-Rollen laden
        champion_roles = load_json("data/champion/roles.json")

        # Alle zentralen Daten bündeln, inkl. Emojis!
        self.data = {
            "emojis": self._load_emojis_from_file(),
            "quiz": {
                "questions": quiz_questions,
                "languages": quiz_languages,
                "templates": quiz_templates,
            },
            "wcr": wcr_data,
            "wow": wow_data,
            "champion": {
                "roles": champion_roles,
            },
        }

        logger.info(f"[bot] Core data loaded: {list(self.data.keys())}")

        # Quiz-Konfiguration laden
        load_quiz_config(self)

        # Cogs importieren & registrieren
        from lotus_bot.cogs import (
            backup,
            champion,
            community,
            dev,
            forever,
            giveaway,
            ptcgp,
            quiz,
            wcr,
            website,
            wow,
        )

        await quiz.setup(self)
        await wcr.setup(self)
        await champion.setup(self)
        await ptcgp.setup(self)
        await wow.setup(self)
        await community.setup(self)
        await dev.setup(self)
        await backup.setup(self)
        await website.setup(self)
        await forever.setup(self)
        await giveaway.setup(self)

        await self.tree.sync(guild=self.main_guild)

    async def on_ready(self) -> None:
        """Log when the bot is fully ready."""
        if not isinstance(self.main_guild, discord.Guild):
            guild = self.get_guild(self.main_guild_id)
            if guild:
                self.main_guild = guild
        # Emojis erst exportieren, wenn die Guild-Daten vorhanden sind
        await self._export_emojis()
        # Gespeicherte Emojis in zentrale Daten übernehmen
        if hasattr(self, "data"):
            self.data["emojis"] = self._load_emojis_from_file()
        logger.info(f"Bot ready! Logged in as {self.user} (ID: {self.user.id})")

    async def _export_emojis(self):
        """Exportiert alle Server-Emojis in eine JSON-Datei und aktualisiert die bot-Daten."""
        emojis = {e.name: str(e) for e in self.emojis}
        with open("data/emojis.json", "w", encoding="utf-8") as f:
            json.dump(emojis, f, ensure_ascii=False, indent=2)
        logger.info(f"{len(emojis)} emojis exported.")
        if hasattr(self, "data"):
            self.data["emojis"] = emojis

    def _load_emojis_from_file(self):
        """Lädt Emojis aus JSON-Datei."""
        emoji_file = Path("data/emojis.json")
        if not emoji_file.exists():
            return {}
        with open(emoji_file, "r", encoding="utf-8") as f:
            return json.load(f)

    async def close(self) -> None:
        """Entlade alle Cogs, bevor der Bot beendet wird."""
        for cog_name in list(self.cogs.keys()):
            await self.remove_cog(cog_name)
        await super().close()


if __name__ == "__main__":  # pragma: no cover
    token = os.getenv("bot_key")
    if not token:
        logger.error("Environment variable 'bot_key' is not set.")
        exit(1)

    bot = MyBot()
    bot.run(token)
