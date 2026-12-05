"""UniFi: your UniFi network on the rack, from the console's own local API.

Needs a UniFi console (Cloud Gateway, Dream Machine, Cloud Key or a self-hosted
Network application, version 9 or newer) and an API key made in UniFi Network →
Settings → Control Plane → Integrations. Everything stays on your network: the panel
talks to the console directly and nothing goes to the cloud.

Screens, each shown when there is something to show:
- Internet: download and upload right now, big, with the last ten minutes as a graph.
- Clients: how many devices are on your network, Wi-Fi against wired.
- Gear: every UniFi device with its state and load, a page at a time.
- Top users: who is using the most bandwidth this minute.
- Speed test: the console's last speed test.

The first two and the gear come from the official Integration API. Top users and the
speed test come from the Network application's older API, which newer consoles also
open to API keys; on a console that does not, those two screens simply do not appear.
"""
from __future__ import annotations

import asyncio
import json
import time

import aiohttp
from PIL import Image, ImageDraw

from rackticker import (Module, Plugin, Provider, Snapshot, Storyboard, draw_text, draw_tiny, offload, text_width,
                         tiny_width, triangle)

WHITE, GREY, DIM = (236, 238, 236), (140, 146, 150), (60, 64, 70)
GREEN, AMBER, RED, CYAN, BLUE = (80, 230, 120), (255, 176, 40), (255, 50, 35), (60, 200, 255), (60, 120, 255)

RATE_EVERY, LIST_EVERY, LEGACY_EVERY = 10, 60, 30
HISTORY = 10 * 60
TIMEOUT = 10
PAGE = 200
CARD = {"internet": 7.0, "clients": 5.0, "gear": 6.0, "top": 6.0, "speed": 5.0}


# --- reading the console ---------------------------------------------------------------------

def parse_json(raw):
    return json.loads(raw)


def rate_text(bps):
    """Bits per second as the panel says it: 245M, 1.2G, 830K."""
    if bps is None:
        return "--"
    bps = max(0.0, float(bps))
    for unit, size in (("G", 1e9), ("M", 1e6), ("K", 1e3)):
        if bps >= size:
            value = bps / size
            return f"{value:.1f}{unit}" if value < 10 else f"{value:.0f}{unit}"
    return f"{bps:.0f}"


def kind(device):
    """gateway, switch, ap or other, from what the Integration API says a device does."""
    features = {str(f).lower() for f in (device.get("features") or [])}
    model = str(device.get("model") or "").upper()
    if "gateway" in features or model.startswith(("UDM", "UCG", "UXG", "UDR", "USG", "UDW", "UX")):
        return "gateway"
    if "accesspoint" in features or model.startswith(("U6", "U7", "UAP", "UAL", "UAC", "E7")):
        return "ap"
    if "switching" in features or model.startswith(("USW", "US-", "USM", "USP")):
        return "switch"
    return "other"


def devices_from(payload):
    rows = []
    for device in payload.get("data") or []:
        rows.append({"id": device.get("id"), "name": str(device.get("name") or device.get("model") or "Device"),
                     "model": str(device.get("model") or ""), "state": str(device.get("state") or "").upper(),
                     "kind": kind(device)})
    order = {"gateway": 0, "switch": 1, "ap": 2, "other": 3}
    return sorted(rows, key=lambda row: (order[row["kind"]], row["name"].lower()))


def clients_from(pages):
    wifi = wired = vpn = 0
    for payload in pages:
        for client in payload.get("data") or []:
            what = str(client.get("type") or "").upper()
            if what == "WIRELESS":
                wifi += 1
            elif what == "WIRED":
                wired += 1
            else:
                vpn += 1
    return {"total": wifi + wired + vpn, "wifi": wifi, "wired": wired, "other": vpn}


def health_from(payload):
    """WAN name, latency and the last speed test from stat/health, where there is one."""
    found = {}
    for part in payload.get("data") or []:
        system = part.get("subsystem")
        if system == "wan":
            found["isp"] = part.get("isp_name") or part.get("isp_organization") or ""
        elif system == "www":
            if part.get("latency") is not None:
                found["latency"] = part.get("latency")
            if part.get("xput_down") is not None and part.get("speedtest_lastrun"):
                found["speedtest"] = {"down": float(part.get("xput_down") or 0) * 1e6,
                                      "up": float(part.get("xput_up") or 0) * 1e6,
                                      "ping": part.get("speedtest_ping"), "at": float(part["speedtest_lastrun"])}
    return found


def top_from(payload, count=5):
    """The busiest clients right now, by download plus upload rate."""
    rows = []
    for client in payload.get("data") or []:
        # The console counts from the device's side: what it sends (tx) the client receives.
        down = float(client.get("tx_bytes-r") or 0) * 8
        up = float(client.get("rx_bytes-r") or 0) * 8
        if down + up <= 0:
            continue
        name = client.get("name") or client.get("hostname") or client.get("oui") or client.get("mac") or "Device"
        rows.append({"name": str(name), "down": down, "up": up})
    return sorted(rows, key=lambda row: -(row["down"] + row["up"]))[:count]


class Feed(Provider):
    def __init__(self, context):
        self.context = context
        self.session = None
        self.site = None                  # (id, internal reference)
        self.devices, self.clients, self.gateway_stats = [], None, None
        self.health, self.top, self.legacy = {}, [], True
        self.rates = []                   # (time, down bps, up bps)
        self.next_rate = self.next_list = self.next_legacy = 0.0
        self.alerted = set()
        self.key_used = None
        self.task, self.problem, self.shapes = None, None, set()

    def _base(self, settings):
        host = settings["host"].strip().rstrip("/")
        if not host:
            raise ValueError("Type your UniFi console's address in Settings")
        if "://" not in host:
            host = "https://" + host
        return host

    async def _get(self, url, key):
        async with self.session.get(url, headers={"X-API-KEY": key, "Accept": "application/json"},
                                    ssl=None if self.context.settings["check_certificate"] else False) as response:
            if response.status == 401:
                raise PermissionError("UniFi refused the API key")
            response.raise_for_status()
            payload = await offload(parse_json, await response.read())
        if self.context.settings.get("diagnostics"):
            self._shape(url, payload)
        return payload

    def _shape(self, url, payload):
        """Print the field names an endpoint sent, once, to the log: what to check when a
        console's answer differs from the documented one. Names only, never values."""
        import re, sys
        where = re.sub(r"[0-9a-f-]{20,}", "{id}", url.split("://", 1)[-1].split("/", 1)[-1].split("?")[0])
        if where in self.shapes:
            return
        self.shapes.add(where)
        def names(value, depth=0):
            if isinstance(value, dict) and depth < 2:
                return {key: names(item, depth + 1) for key, item in value.items()}
            if isinstance(value, list):
                return [names(value[0], depth + 1)] if value else []
            return type(value).__name__
        print(f"unifi shape {where}: {json.dumps(names(payload))[:1500]}", file=sys.stderr)

    async def _site(self, base, key, wanted):
        payload = await self._get(f"{base}/proxy/network/integration/v1/sites?limit=50", key)
        sites = payload.get("data") or []
        if not sites:
            raise ValueError("The console has no sites")
        wanted = wanted.strip().lower()
        for site in sites:
            if wanted in (str(site.get("internalReference", "")).lower(), str(site.get("name", "")).lower()):
                return site["id"], site.get("internalReference") or "default"
        return sites[0]["id"], sites[0].get("internalReference") or "default"

    async def _clients(self, base, key, site):
        pages, offset = [], 0
        while offset < 2000:
            page = await self._get(f"{base}/proxy/network/integration/v1/sites/{site}/clients"
                                   f"?limit={PAGE}&offset={offset}", key)
            pages.append(page)
            offset += PAGE
            if offset >= int(page.get("totalCount") or 0):
                break
        return clients_from(pages)

    async def _cycle(self, settings, key, base):
        """One pass over whatever is due. Runs in the worker, never against the round's deadline."""
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT))
        if self.site is None:
            self.site = await self._site(base, key, settings["site"])
        site_id, reference = self.site
        clock, now = time.monotonic(), time.time()
        root = f"{base}/proxy/network/integration/v1/sites/{site_id}"
        if clock >= self.next_list:
            self.next_list = clock + LIST_EVERY
            devices, clients = await asyncio.gather(self._get(f"{root}/devices?limit={PAGE}", key),
                                                    self._clients(base, key, site_id), return_exceptions=True)
            if isinstance(devices, PermissionError):
                self.next_list = clock + LIST_EVERY
                raise devices
            if not isinstance(devices, Exception):
                self.devices = devices_from(devices)
                self._alerts(settings)
            if not isinstance(clients, Exception):
                self.clients = clients
        gateway = next((d for d in self.devices if d["kind"] == "gateway"), None)
        if gateway and clock >= self.next_rate:
            self.next_rate = clock + RATE_EVERY
            try:
                stats = await self._get(f"{root}/devices/{gateway['id']}/statistics/latest", key)
                uplink = stats.get("uplink") or {}
                self.gateway_stats = {"cpu": stats.get("cpuUtilizationPct"), "memory": stats.get("memoryUtilizationPct"),
                                      "uptime": stats.get("uptimeSec")}
                # The gateway's uplink is the internet: what it receives is your download.
                down, up = uplink.get("rxRateBps"), uplink.get("txRateBps")
                if down is not None or up is not None:
                    self.rates = [r for r in self.rates if now - r[0] < HISTORY] + [(now, down or 0, up or 0)]
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                pass
        if self.legacy and clock >= self.next_legacy:
            self.next_legacy = clock + LEGACY_EVERY
            legacy = f"{base}/proxy/network/api/s/{reference}"
            health, top = await asyncio.gather(self._get(f"{legacy}/stat/health", key),
                                               self._get(f"{legacy}/stat/sta", key), return_exceptions=True)
            if isinstance(health, PermissionError) and isinstance(top, PermissionError):
                self.legacy = False       # this console keeps the older API to logged-in users
            if not isinstance(health, Exception):
                self.health = health_from(health)
            if not isinstance(top, Exception):
                self.top = top_from(top)

    async def _worker(self, key, base):
        """Talks to the console in its own task: a first visit is a handful of HTTPS requests,
        more than a Pi 3 finishes in the six seconds a round is given."""
        wait = 2
        while True:
            try:
                await self._cycle(self.context.settings, key, base)
                self.problem, wait = None, 2
            except asyncio.CancelledError:
                raise
            except PermissionError as exc:
                self.problem, wait = str(exc), 120           # a refused key will not fix itself in seconds
            except Exception as exc:
                self.problem = f"UniFi console not answering ({type(exc).__name__})"
                wait = min(60, wait * 2)
            await asyncio.sleep(wait)

    async def fetch(self):
        settings = self.context.settings
        key = settings["api_key"].strip()
        if not key:
            raise ValueError("Add your UniFi API key in Settings (UniFi Network → Settings → Control Plane → Integrations)")
        base = self._base(settings)
        if (key, base) != self.key_used or self.task is None or self.task.done():
            if self.task is not None:
                self.task.cancel()
            if (key, base) != self.key_used:          # a new key or console: start over
                self.site, self.legacy, self.problem = None, True, None
                self.devices, self.clients, self.rates, self.health, self.top = [], None, [], {}, []
                self.next_rate = self.next_list = self.next_legacy = 0.0
            self.key_used = (key, base)
            self.task = asyncio.ensure_future(self._worker(key, base))
        if not (self.devices or self.clients):
            if self.problem:
                raise RuntimeError(self.problem)
            return Snapshot(None)
        return Snapshot({"devices": self.devices, "clients": self.clients, "gateway": self.gateway_stats,
                         "rates": list(self.rates), "health": self.health, "top": self.top, "checked": True})

    def _alerts(self, settings):
        if not settings["alert"]:
            return
        for device in self.devices:
            down = device["state"] == "OFFLINE"
            if down and device["id"] not in self.alerted:
                self.alerted.add(device["id"])
                self.context.emit_event("unifi", 15)
            elif not down:
                self.alerted.discard(device["id"])

    async def close(self):
        if self.task is not None:
            self.task.cancel()
        if self.session and not self.session.closed:
            await self.session.close()


# --- the screen --------------------------------------------------------------------------------

def ago(seconds):
    seconds = max(0, int(seconds))
    if seconds < 3600:
        return f"{max(1, seconds // 60)}M AGO"
    if seconds < 86400:
        return f"{seconds // 3600}H AGO"
    return f"{seconds // 86400}D AGO"


def fit_tiny(name, room):
    """Whole words of the name in the tiny font that fit in room pixels."""
    upper, kept = name.upper(), ""
    if tiny_width(upper) <= room:
        return upper
    for word in upper.split():
        trial = f"{kept} {word}".strip()
        if tiny_width(trial) > room:
            break
        kept = trial
    return kept or upper[:max(1, room // 4)]


def fit(name, room):
    if text_width(name, 1, True) <= room:
        return name, True
    return fit_tiny(name, room), False


STATE_COLOR = {"ONLINE": GREEN, "OFFLINE": RED}
KIND_LABEL = {"gateway": "GATEWAY", "switch": "SWITCH", "ap": "WI-FI AP", "other": "DEVICE"}


class UniFi(Module):
    name = "unifi"
    event_priority = 28

    def __init__(self):
        self.story = Storyboard()

    def refresh_interval(self, context):
        return 1 / context.config["display"]["fps"]

    def _data(self, context):
        snap = context.snapshots.get(self.name)
        return snap.data if snap and isinstance(snap.data, dict) and snap.data.get("checked") else None

    def available(self, context):
        return self._data(context) is not None

    def hold(self, context):
        return self.story.hold()

    @staticmethod
    def cards(data):
        cards = []
        if data["rates"]:
            cards.append(("internet", 0))
        if data["clients"]:
            cards.append(("clients", 0))
        offline = [d for d in data["devices"] if d["state"] == "OFFLINE"]
        gear = offline + [d for d in data["devices"] if d not in offline]
        cards += [("gear", index) for index in range(0, len(gear), 3)]
        if data["top"]:
            cards.append(("top", 0))
        if (data["health"] or {}).get("speedtest"):
            cards.append(("speed", 0))
        return cards, gear

    def render(self, context):
        frame = Image.new("RGB", (128, 32))
        data = self._data(context)
        t, now = context.animation_time, context.now.timestamp()
        if data is None:
            draw_text(frame, "Reaching UniFi", 2, 12, GREY, mixed=True)
            return frame
        cards, gear = self.cards(data)
        if not cards:
            draw_text(frame, "UniFi: no data", 2, 12, GREY, mixed=True)
            return frame
        offline = [d for d in gear if d["state"] == "OFFLINE"]
        if offline and t < 4:          # something is down: say so first
            self._gear(frame, offline[:3], t, alarm=True)
            return frame

        def build(visit):
            return [(card, CARD[card[0]]) for card in cards]

        self.story.sync(t, build, context.scene)
        (card, index), local, _ = self.story.current(t, build) or (cards[0], t, 0)
        if card == "internet":
            self._internet(frame, data, local)
        elif card == "clients":
            self._clients(frame, data, local)
        elif card == "gear":
            self._gear(frame, gear[index:index + 3], local)
        elif card == "top":
            self._top(frame, data["top"], local)
        else:
            self._speed(frame, data["health"]["speedtest"], now)
        return frame

    @staticmethod
    def _internet(frame, data, local):
        _, down, up = data["rates"][-1]
        isp = (data["health"] or {}).get("isp") or ""
        draw_tiny(frame, "INTERNET NOW", 0, 0, GREY)
        if isp and tiny_width("INTERNET NOW") + 6 + tiny_width(isp.upper()) <= 128:
            draw_tiny(frame, isp.upper(), 128 - tiny_width(isp.upper()), 0, GREY)
        triangle(frame, 0, 11, False, GREEN)
        text = rate_text(down)
        draw_text(frame, text, 7, 7, GREEN, scale=2, smooth=True)
        x = 7 + text_width(text, 2) + 6
        triangle(frame, x, 12, True, CYAN)
        draw_text(frame, rate_text(up), x + 7, 10, CYAN)
        draw_tiny(frame, "BPS", 128 - tiny_width("BPS"), 12, GREY)
        UniFi._graph(frame, data["rates"], local)

    @staticmethod
    def _graph(frame, rates, local):
        """Ten minutes of download (green) with upload (cyan) over it, drawn in from the left."""
        draw = ImageDraw.Draw(frame)
        top, bottom = 24, 31
        now = rates[-1][0]
        columns = {}
        for at, down, up in rates:
            x = 127 - int((now - at) / HISTORY * 127)
            old = columns.get(x, (0, 0))
            columns[x] = (max(old[0], down), max(old[1], up))
        values = sorted(max(d, u) for d, u in columns.values())
        peak = max(1e6, values[int(len(values) * .9)] if values else 1e6)   # one burst does not flatten the rest
        shown = min(128, int(local * 128) + 1)
        for x, (down, up) in columns.items():
            if x >= shown:
                continue
            height = max(1, min(bottom - top + 1, round(down / peak * (bottom - top + 1))))
            draw.line((x, bottom - height + 1, x, bottom), fill=GREEN)
            lift = min(bottom - top + 1, round(up / peak * (bottom - top + 1)))
            if lift:
                draw.point((x, bottom - lift + 1), fill=CYAN)

    @staticmethod
    def _clients(frame, data, local):
        clients = data["clients"]
        draw_tiny(frame, "ON YOUR NETWORK", 0, 0, GREY)
        count = str(clients["total"])
        draw_text(frame, count, 0, 7, WHITE, scale=2, smooth=True)
        draw_tiny(frame, "DEVICES", text_width(count, 2) + 4, 16, GREY)
        rows = [("WI-FI", clients["wifi"], BLUE), ("WIRED", clients["wired"], GREEN)]
        if clients["other"]:
            rows.append(("VPN", clients["other"], AMBER))
        for index, (label, value, color) in enumerate(rows):
            y = 7 + index * 6
            draw_tiny(frame, label, 86, y, GREY)
            draw_tiny(frame, str(value), 128 - tiny_width(str(value)), y, color)
        draw = ImageDraw.Draw(frame)
        total = max(1, clients["total"])
        grow = min(1.0, local / .8)
        x = 0
        for _, value, color in rows:
            width = round(128 * value / total * grow)
            if width:
                draw.rectangle((x, 26, min(127, x + width - 1), 30), fill=color)
            x += width

    @staticmethod
    def _gear(frame, rows, local, alarm=False):
        draw = ImageDraw.Draw(frame)
        for index, device in enumerate(rows):
            if local < index * .15:
                continue
            y = 1 + index * 11
            color = STATE_COLOR.get(device["state"], AMBER)
            if alarm and int(local * 3) % 2:
                color = (120, 20, 15)
            draw.rectangle((0, y + 1, 4, y + 5), fill=color)
            right = device["state"] if device["state"] not in ("ONLINE", "") else KIND_LABEL[device["kind"]]
            draw_tiny(frame, right, 128 - tiny_width(right), y + 1, color if device["state"] != "ONLINE" else GREY)
            name, mixed = fit(device["name"], 128 - tiny_width(right) - 6 - 8)
            ink = WHITE if device["state"] == "ONLINE" else color
            if mixed:
                draw_text(frame, name, 8, y, ink, mixed=True)
            else:
                draw_tiny(frame, name, 8, y + 1, ink)

    @staticmethod
    def _top(frame, rows, local):
        draw_tiny(frame, "BUSIEST RIGHT NOW", 0, 0, GREY)
        for index, row in enumerate(rows[:3]):
            if local < index * .2:
                continue
            y = 8 + index * 8
            rate = rate_text(row["down"] + row["up"])
            draw_tiny(frame, rate, 128 - tiny_width(rate), y, GREEN)
            draw_tiny(frame, fit_tiny(row["name"], 128 - tiny_width(rate) - 6), 0, y, WHITE)

    @staticmethod
    def _speed(frame, test, now):
        draw_tiny(frame, "LAST SPEED TEST", 0, 0, GREY)
        when = ago(now - test["at"])
        draw_tiny(frame, when, 128 - tiny_width(when), 0, GREY)
        triangle(frame, 0, 11, False, GREEN)
        down = rate_text(test["down"])
        draw_text(frame, down, 7, 7, GREEN, scale=2, smooth=True)
        x = 7 + text_width(down, 2) + 6
        triangle(frame, x, 12, True, CYAN)
        draw_text(frame, rate_text(test["up"]), x + 7, 10, CYAN)
        if test.get("ping") is not None:
            ping = f"PING {round(float(test['ping']))} MS"
            draw_tiny(frame, ping, 0, 26, GREY)


def validate_settings(settings):
    host = str(settings.get("host", "")).strip()
    if " " in host:
        raise ValueError("The console address has no spaces, like 192.168.1.1")


plugin = Plugin(
    "unifi", "UniFi", module=UniFi, provider=Feed, validate_settings=validate_settings,
    defaults={"host": "", "api_key": "", "site": "default", "alert": True, "check_certificate": False,
              "diagnostics": False},
    help={"host": "Your UniFi console's address on your network, like 192.168.1.1",
          "api_key": "Make one in UniFi Network → Settings → Control Plane → Integrations",
          "site": "Which site to show, by name; the first one if none matches",
          "alert": "Take over the display when a UniFi device goes offline",
          "check_certificate": "Consoles use their own certificate; leave off unless you gave yours a real one",
          "diagnostics": "Write the field names the console sends to the log (never values), for fixing this plugin"},
    ui={"host": {"label": "Console address"}, "api_key": {"type": "secret", "label": "API key"},
        "site": {"advanced": True}, "alert": {"label": "Take over when gear goes offline"},
        "check_certificate": {"advanced": True, "label": "Check the console's certificate"},
        "diagnostics": {"advanced": True}},
)
