"""The how-to post in the market forum is switched off."""

from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

from lotus_bot.cogs.wow.marketplace_cog import MarketplaceCog
from lotus_bot.cogs.wow.marketplace_data import MarketplaceData

pytestmark = pytest.mark.asyncio

_OPEN = []


@pytest_asyncio.fixture(autouse=True)
async def _close_databases():
    yield
    for data in _OPEN:
        await data.close()
    _OPEN.clear()


class _Bot:
    def __init__(self, thread=None):
        self.thread = thread
        self.views = []
        self.data = {}
        self.fetch_channel = AsyncMock(return_value=None)

    def get_channel(self, channel_id):
        return self.thread

    def add_view(self, view):
        self.views.append(view)

    def get_cog(self, name):
        return None

    async def wait_until_ready(self):
        return


def _thread(parent_id):
    thread = MagicMock(spec=discord.Thread)
    thread.parent_id = parent_id
    thread.delete = AsyncMock()
    return thread


async def _market_cog(tmp_path, thread):
    cog = MarketplaceCog(_Bot(thread))
    for task in list(cog.tasks):  # the startup publish must not race the test
        task.cancel()
    cog.data = MarketplaceData(str(tmp_path / "marketplace.db"))
    _OPEN.append(cog.data)
    return cog


async def test_market_hub_is_deleted_and_forgotten(tmp_path):
    cog = await _market_cog(tmp_path, None)
    thread = _thread(cog.forum_channel_id)
    cog.bot.thread = thread
    await cog.data.set_setting("hub_thread_id", "77")

    await cog.remove_hub()

    thread.delete.assert_awaited_once()
    assert await cog.data.get_setting("hub_thread_id") == ""


async def test_market_hub_never_deletes_a_thread_of_another_channel(tmp_path):
    cog = await _market_cog(tmp_path, None)
    thread = _thread(parent_id=1)
    cog.bot.thread = thread
    await cog.data.set_setting("hub_thread_id", "77")

    await cog.remove_hub()

    thread.delete.assert_not_awaited()
