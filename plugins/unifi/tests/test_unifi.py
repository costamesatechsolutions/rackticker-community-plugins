import asyncio
from datetime import datetime
import json
from types import SimpleNamespace
import unittest

from aiohttp import web

import plugin as unifi

NOW = 1796470000.0
SITE = "88f7af54-98f8-306a-a1c7-c9349722b1f6"
DEVICES = {"offset": 0, "limit": 200, "count": 4, "totalCount": 4, "data": [
    {"id": "gw", "name": "Cloud Gateway Ultra", "model": "UCG-Ultra", "state": "ONLINE", "features": ["switching"]},
    {"id": "sw", "name": "Rack switch", "model": "USW-Lite-8-PoE", "state": "ONLINE", "features": ["switching"]},
    {"id": "ap1", "name": "Living room", "model": "U6-Lite", "state": "ONLINE", "features": ["accessPoint"]},
    {"id": "ap2", "name": "Garage", "model": "U6-Mesh", "state": "OFFLINE", "features": ["accessPoint"]}]}
CLIENTS = [{"type": "WIRELESS"}] * 30 + [{"type": "WIRED"}] * 9 + [{"type": "VPN"}]
STATS = {"uptimeSec": 900000, "cpuUtilizationPct": 12.5, "memoryUtilizationPct": 41.0,
         "uplink": {"txRateBps": 18_400_000, "rxRateBps": 245_000_000}}
HEALTH = {"data": [{"subsystem": "wan", "isp_name": "Example Fiber"},
                   {"subsystem": "www", "latency": 9, "xput_down": 912.4, "xput_up": 41.2, "speedtest_ping": 7,
                    "speedtest_lastrun": NOW - 3 * 3600}]}
STA = {"data": [{"name": "Living room TV", "tx_bytes-r": 3_000_000, "rx_bytes-r": 20_000},
                {"hostname": "work-laptop", "tx_bytes-r": 400_000, "rx_bytes-r": 900_000},
                {"hostname": "idle-phone", "tx_bytes-r": 0, "rx_bytes-r": 0}]}


def console(asked, legacy=True, key="good"):
    async def guard(request, payload):
        asked.append(request.path)
        if request.headers.get("X-API-KEY") != key:
            return web.json_response({"error": {"code": 401, "message": "Unauthorized"}}, status=401)
        return web.json_response(payload)

    async def sites(request):
        return await guard(request, {"data": [{"id": SITE, "internalReference": "default", "name": "Default"}]})

    async def devices(request):
        return await guard(request, DEVICES)

    async def clients(request):
        offset, limit = int(request.query.get("offset", 0)), int(request.query.get("limit", 200))
        return await guard(request, {"offset": offset, "limit": limit, "totalCount": len(CLIENTS),
                                     "data": CLIENTS[offset:offset + limit]})

    async def stats(request):
        return await guard(request, STATS)

    async def health(request):
        if not legacy:
            return web.json_response({}, status=401)
        return await guard(request, HEALTH)

    async def sta(request):
        if not legacy:
            return web.json_response({}, status=401)
        return await guard(request, STA)

    app = web.Application()
    root = "/proxy/network/integration/v1/sites"
    app.add_routes([web.get(root, sites), web.get(f"{root}/{SITE}/devices", devices),
                    web.get(f"{root}/{SITE}/clients", clients),
                    web.get(f"{root}/{SITE}/devices/gw/statistics/latest", stats),
                    web.get("/proxy/network/api/s/default/stat/health", health),
                    web.get("/proxy/network/api/s/default/stat/sta", sta)])
    return app


async def run_feed(settings, legacy=True, rounds=1):
    asked = []
    runner = web.AppRunner(console(asked, legacy))
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    full = {**unifi.plugin.defaults, "host": f"http://127.0.0.1:{port}", **settings}
    events = []
    feed = unifi.Feed(SimpleNamespace(settings=full, emit_event=lambda *a: events.append(a) or True))
    results = []
    try:
        for _ in range(rounds):
            result = None
            for _ in range(40):                  # the worker answers a moment after the first round
                try:
                    result = await feed.fetch()
                except Exception as exc:
                    result = exc
                if isinstance(result, Exception) or (result is not None and result.data):
                    break
                await asyncio.sleep(0.02)
            results.append(result)
    finally:
        await feed.close()
        await runner.cleanup()
    return results, asked, events


def context(data, t=1.0):
    return SimpleNamespace(now=datetime.fromtimestamp(NOW).astimezone(), animation_time=t, scene=1,
                           config={"display": {"fps": 30}, "plugins": {"unifi": dict(unifi.plugin.defaults)}},
                           snapshots={"unifi": SimpleNamespace(data=data)})


class ReadingTests(unittest.TestCase):
    def test_reads_a_whole_console(self):
        (snap,), asked, events = asyncio.run(run_feed({"api_key": "good"}))
        data = snap.data
        self.assertEqual([d["kind"] for d in data["devices"]], ["gateway", "switch", "ap", "ap"])
        self.assertEqual(data["clients"], {"total": 40, "wifi": 30, "wired": 9, "other": 1})
        self.assertEqual(data["rates"][-1][1:], (245_000_000, 18_400_000))
        self.assertEqual(data["health"]["isp"], "Example Fiber")
        self.assertEqual(data["top"][0]["name"], "Living room TV")
        self.assertEqual(len(data["top"]), 2)                         # idle clients are left out
        self.assertEqual(len(events), 1)                              # the offline AP takes over once

    def test_older_api_closed_leaves_the_rest(self):
        results, asked, _ = asyncio.run(run_feed({"api_key": "good"}, legacy=False))
        data = results[0].data
        self.assertTrue(data["devices"])
        self.assertEqual(data["top"], [])
        self.assertEqual(data["health"], {})

    def test_wrong_key_and_no_key(self):
        (result,), _, _ = asyncio.run(run_feed({"api_key": "wrong"}))
        self.assertIn("refused the API key", str(result))
        (result,), asked, _ = asyncio.run(run_feed({"api_key": ""}))
        self.assertIn("API key", str(result))
        self.assertEqual(asked, [])

    def test_rounds_do_not_reask_lists(self):
        results, asked, _ = asyncio.run(run_feed({"api_key": "good"}, rounds=4))
        self.assertEqual(sum(1 for p in asked if p.endswith("/devices")), 1)
        self.assertEqual(sum(1 for p in asked if p.endswith("/sites")), 1)

    def test_rates_read_like_the_panel(self):
        self.assertEqual(unifi.rate_text(245_000_000), "245M")
        self.assertEqual(unifi.rate_text(1_240_000_000), "1.2G")
        self.assertEqual(unifi.rate_text(830_000), "830K")
        self.assertEqual(unifi.rate_text(None), "--")


class DiagnosticsTests(unittest.TestCase):
    def test_logs_field_names_not_values(self):
        import contextlib, io
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            asyncio.run(run_feed({"api_key": "good", "diagnostics": True}))
        text = log.getvalue()
        self.assertIn("unifi shape proxy/network/integration/v1/sites/{id}/devices", text)
        self.assertIn("rxRateBps", text)
        self.assertNotIn("Example Fiber", text)
        self.assertNotIn("Living room", text)


class ScreenTests(unittest.TestCase):
    def data(self):
        (snap,), _, _ = asyncio.run(run_feed({"api_key": "good"}))
        return snap.data

    def test_every_card_draws_something_different(self):
        data = self.data()
        cards, _ = unifi.UniFi.cards(data)
        self.assertEqual([c[0] for c in cards], ["internet", "clients", "gear", "gear", "top", "speed"])
        module = unifi.UniFi()
        frames = set()
        t = 4.5
        for card, _ in cards:
            frames.add(module.render(context(data, t)).tobytes())
            t += unifi.CARD[card] if card != "gear" else unifi.CARD["gear"]
        self.assertGreaterEqual(len(frames), 5)

    def test_offline_gear_comes_first(self):
        data = self.data()
        frame = unifi.UniFi().render(context(data, 0.1))
        self.assertTrue(any(r > 200 and g < 80 for r, g, b in zip(*[iter(frame.tobytes())] * 3)))

    def test_waiting(self):
        self.assertFalse(unifi.UniFi().available(context(None)))


if __name__ == "__main__":
    unittest.main()
