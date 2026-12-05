"""A source that stops answering must not be asked again on every five-second round.

Free services block a household (sometimes every user of a client) that keeps asking:
CelesTrak did exactly that. Each provider here is pointed at a source that fails, asked
for a round five times, and must not have asked more often than on its first round."""
import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest

try:
    import aiohttp
    import rackticker  # noqa: F401  (the plugins import it)
except ImportError:                     # no RackTicker beside us
    aiohttp = None

PLUGINS = Path(__file__).resolve().parents[1] / "plugins"
HOME = {"latitude": 33.64, "longitude": -117.92}


def load(name):
    spec = importlib.util.spec_from_file_location(f"polite_{name}", PLUGINS / name / "plugin.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Refused:
    """What every request gets: no answer, or for a login a flat no."""
    def __init__(self, asked, status=None):
        self.asked, self.status, self.headers = asked, status, {}

    async def __aenter__(self):
        self.asked.append(1)
        if self.status is None:
            raise aiohttp.ClientConnectionError("no answer")
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, **_):
        return {"error": "invalid_grant"}

    def raise_for_status(self):
        raise aiohttp.ClientResponseError(None, (), status=self.status)


class Session:
    closed = False

    def __init__(self):
        self.asked = []

    def get(self, *_, **__):
        return Refused(self.asked)

    def post(self, *_, **__):
        return Refused(self.asked, status=400)

    async def close(self):
        pass


@unittest.skipIf(aiohttp is None, "clone RackTicker beside this repository to run these")
class PoliteTests(unittest.TestCase):
    def rounds(self, name, settings=None, prepare=None):
        module = load(name)
        plugin = module.plugin
        full = {**(plugin.defaults or {}), **(settings or {})}
        provider = plugin.provider(SimpleNamespace(settings=full, emit_event=lambda *a: True))
        session = Session()
        provider.session = session
        if prepare:
            prepare(module, provider, session)

        async def run():
            counts = []
            for _ in range(5):
                try:
                    await provider.fetch()
                except Exception:
                    pass
                counts.append(len(session.asked))
            return counts

        counts = asyncio.run(run())
        self.assertGreater(counts[0], 0, f"{name} never asked")
        self.assertEqual(counts[-1], counts[0], f"{name} asked again on every round: {counts}")

    def test_markets(self):
        self.rounds("markets")

    def test_f1(self):
        self.rounds("f1")

    def test_traffic(self):
        self.rounds("traffic", HOME)

    def test_quakes(self):
        self.rounds("quakes", HOME)

    def test_space_weather(self):
        self.rounds("space_weather", HOME)

    def test_onboard(self):
        self.rounds("onboard")

    def test_now_playing_expired_login(self):
        def prepare(module, provider, session):
            provider.sources = {"spotify": module.Spotify(session), "home_assistant": module.HomeAssistant(session)}
        self.rounds("now_playing", {"spotify_client_id": "client", "spotify_refresh_token": "seed"}, prepare)


if __name__ == "__main__":
    unittest.main()
