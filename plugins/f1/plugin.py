"""Formula 1: a start-light gantry counting down to lights out, the last race's
podium and the championship fight; between seasons, the new champion, the
finale and seventy-odd years of title history. Key-free Jolpica (Ergast-compatible) API."""
from __future__ import annotations

import asyncio
from datetime import datetime
import math
import random
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
from PIL import ImageDraw

from rackticker import Plugin, Provider, Snapshot, Module, new_frame, draw_text
from app.core.fonts import draw_tiny, text_width, tiny_width
from app.core.fx import dim, ease_out
from app.core.renderer import GREEN, MUTED, WHITE, transition
from app.modules.base import missing, stale_marker


ROOT = "https://api.jolpi.ca/ergast/f1/"
BASE = ROOT + "current/"
API = BASE + "next/races.json"
F1_RED, GOLD = (225, 6, 0), (255, 214, 70)
PAGE_SECONDS = 8.0
SESSIONS = (("FirstPractice", "FP1"), ("SecondPractice", "FP2"), ("ThirdPractice", "FP3"),
            ("SprintQualifying", "SPRINT QUALI"), ("SprintShootout", "SHOOTOUT"), ("Sprint", "SPRINT"),
            ("Qualifying", "QUALI"))
TEAM_COLORS = {"mercedes": (0, 210, 190), "ferrari": (230, 20, 20), "red_bull": (60, 100, 255),
               "mclaren": (255, 135, 0), "aston_martin": (0, 170, 125), "alpine": (0, 144, 255),
               "williams": (70, 140, 255), "rb": (120, 160, 255), "racing_bulls": (120, 160, 255),
               "sauber": (0, 220, 60), "audi": (210, 210, 215), "haas": (182, 186, 189),
               "cadillac": (230, 200, 120)}
# Drivers' world champions before the seasons Jolpica serves live. History does not
# change, and Jolpica has no all-seasons query (one request per year would eat the
# hourly allowance), so the table ships with the plugin. Add each new champion here;
# until then the latest finished season comes live from the standings.
CHAMPIONS = (
    (1950, "FARINA", "ALFA ROMEO"), (1951, "FANGIO", "ALFA ROMEO"), (1952, "ASCARI", "FERRARI"),
    (1953, "ASCARI", "FERRARI"), (1954, "FANGIO", "MERCEDES"), (1955, "FANGIO", "MERCEDES"),
    (1956, "FANGIO", "FERRARI"), (1957, "FANGIO", "MASERATI"), (1958, "HAWTHORN", "FERRARI"),
    (1959, "BRABHAM", "COOPER"), (1960, "BRABHAM", "COOPER"), (1961, "P. HILL", "FERRARI"),
    (1962, "G. HILL", "BRM"), (1963, "CLARK", "LOTUS"), (1964, "SURTEES", "FERRARI"),
    (1965, "CLARK", "LOTUS"), (1966, "BRABHAM", "BRABHAM"), (1967, "HULME", "BRABHAM"),
    (1968, "G. HILL", "LOTUS"), (1969, "STEWART", "MATRA"), (1970, "RINDT", "LOTUS"),
    (1971, "STEWART", "TYRRELL"), (1972, "FITTIPALDI", "LOTUS"), (1973, "STEWART", "TYRRELL"),
    (1974, "FITTIPALDI", "MCLAREN"), (1975, "LAUDA", "FERRARI"), (1976, "HUNT", "MCLAREN"),
    (1977, "LAUDA", "FERRARI"), (1978, "ANDRETTI", "LOTUS"), (1979, "SCHECKTER", "FERRARI"),
    (1980, "JONES", "WILLIAMS"), (1981, "PIQUET", "BRABHAM"), (1982, "K. ROSBERG", "WILLIAMS"),
    (1983, "PIQUET", "BRABHAM"), (1984, "LAUDA", "MCLAREN"), (1985, "PROST", "MCLAREN"),
    (1986, "PROST", "MCLAREN"), (1987, "PIQUET", "WILLIAMS"), (1988, "SENNA", "MCLAREN"),
    (1989, "PROST", "MCLAREN"), (1990, "SENNA", "MCLAREN"), (1991, "SENNA", "MCLAREN"),
    (1992, "MANSELL", "WILLIAMS"), (1993, "PROST", "WILLIAMS"), (1994, "SCHUMACHER", "BENETTON"),
    (1995, "SCHUMACHER", "BENETTON"), (1996, "D. HILL", "WILLIAMS"), (1997, "VILLENEUVE", "WILLIAMS"),
    (1998, "HAKKINEN", "MCLAREN"), (1999, "HAKKINEN", "MCLAREN"), (2000, "SCHUMACHER", "FERRARI"),
    (2001, "SCHUMACHER", "FERRARI"), (2002, "SCHUMACHER", "FERRARI"), (2003, "SCHUMACHER", "FERRARI"),
    (2004, "SCHUMACHER", "FERRARI"), (2005, "ALONSO", "RENAULT"), (2006, "ALONSO", "RENAULT"),
    (2007, "RAIKKONEN", "FERRARI"), (2008, "HAMILTON", "MCLAREN"), (2009, "BUTTON", "BRAWN"),
    (2010, "VETTEL", "RED BULL"), (2011, "VETTEL", "RED BULL"), (2012, "VETTEL", "RED BULL"),
    (2013, "VETTEL", "RED BULL"), (2014, "HAMILTON", "MERCEDES"), (2015, "HAMILTON", "MERCEDES"),
    (2016, "N. ROSBERG", "MERCEDES"), (2017, "HAMILTON", "MERCEDES"), (2018, "HAMILTON", "MERCEDES"),
    (2019, "HAMILTON", "MERCEDES"), (2020, "HAMILTON", "MERCEDES"), (2021, "VERSTAPPEN", "RED BULL"),
    (2022, "VERSTAPPEN", "RED BULL"), (2023, "VERSTAPPEN", "RED BULL"), (2024, "VERSTAPPEN", "RED BULL"),
    (2025, "NORRIS", "MCLAREN"), (2026, "ANTONELLI", "MERCEDES"))
HISTORY_COLORS = {"ALFA ROMEO": (200, 20, 40), "MASERATI": (0, 90, 220), "COOPER": (0, 160, 80),
                  "BRM": (0, 140, 70), "LOTUS": (230, 190, 0), "BRABHAM": (0, 120, 230),
                  "MATRA": (0, 80, 230), "TYRRELL": (0, 100, 230), "BENETTON": (0, 180, 90),
                  "RENAULT": (255, 210, 0), "BRAWN": (200, 240, 0)}


def _stamp(entry):
    return datetime.fromisoformat(f"{entry['date']}T{entry.get('time', '00:00:00Z')}".replace("Z", "+00:00"))


def _short(name):
    return str(name).replace(" Grand Prix", " GP").upper()


def _code(driver):
    return str(driver.get("code") or driver.get("familyName", "???")[:3]).upper()[:3]


def team_color(team):
    key = str(team).lower().replace(" ", "_")
    return TEAM_COLORS.get(key) or HISTORY_COLORS.get(str(team).upper()) or (170, 170, 180)


def champions(live=None):
    """The shipped table plus a season Jolpica has finished since: (year, NAME, TEAM)."""
    rows = list(CHAMPIONS)
    if live and live["season"] > rows[-1][0]:
        rows.append((live["season"], live["name"], live["team_name"]))
    return rows


def title_counts(rows):
    counts = {}
    for year, name, team in rows:
        total, _, _ = counts.get(name, (0, 0, team))
        counts[name] = (total + 1, year, team)
    # Most titles first; ties go to whoever won the most recent one.
    return sorted(((total, last, name, team) for name, (total, last, team) in counts.items()), reverse=True)


def local_clock(moment, zone):
    local = moment.astimezone(zone)
    hour = local.strftime("%I").lstrip("0") or "12"
    return f"{local:%a} {hour}:{local:%M}{local:%p}".upper()


def normalize(payload, timezone_name):
    try:
        races = payload["MRData"]["RaceTable"]["Races"]
        if not races:
            return None  # the season is over and next year's calendar is not posted yet
        raw = races[0]
        zone = ZoneInfo(timezone_name)
        start = _stamp(raw)
        race, circuit = _short(raw["raceName"]), str(raw["Circuit"]["circuitName"]).upper()
        locality = str((raw["Circuit"].get("Location") or {}).get("locality") or "").upper()
        sessions = [(label, _stamp(raw[key])) for key, label in SESSIONS
                    if isinstance(raw.get(key), dict) and raw[key].get("date")]
    except (KeyError, IndexError, TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Invalid F1 schedule response") from exc
    if not 1 <= len(race) <= 64 or not 1 <= len(circuit) <= 64:
        raise ValueError("Invalid F1 race labels")
    local = start.astimezone(zone)
    hour = local.strftime("%I").lstrip("0") or "12"
    return {"race": race, "circuit": circuit, "locality": locality[:16], "start": start,
            "when": f"{local:%a %b} {local.day} {hour}:{local:%M%p}".upper(),
            "round": str(raw.get("round") or "-")[:2], "season": int(raw.get("season") or 0),
            "sessions": tuple(sorted(sessions + [("RACE", start)], key=lambda row: row[1]))}


def podium(payload):
    try:
        race = payload["MRData"]["RaceTable"]["Races"][0]
        rows = tuple((_code(row["Driver"]), str(row["Constructor"]["constructorId"])) for row in race["Results"][:3])
    except (KeyError, IndexError, TypeError):
        return None
    if len(rows) != 3:
        return None
    return {"race": _short(race["raceName"]), "podium": rows, "season": int(race.get("season") or 0),
            "round": int(race.get("round") or 0)}


def _standings_list(payload):
    lists = payload["MRData"]["StandingsTable"]["StandingsLists"]
    return lists[0] if lists else None


def standings(payload):
    """Top three drivers, plus the leader as a possible champion."""
    try:
        table = _standings_list(payload)
        if table is None:
            return None, None
        rows = table["DriverStandings"]
        top = tuple((int(row["position"]), _code(row["Driver"]),
                     str((row.get("Constructors") or [{}])[0].get("constructorId", "")),
                     round(float(row["points"]))) for row in rows[:3])
        first, team = rows[0], (rows[0].get("Constructors") or [{}])[0]
        leader = {"season": int(table["season"]), "round": int(table.get("round") or 0),
                  "name": str(first["Driver"]["familyName"]).upper()[:12],
                  "team": str(team.get("constructorId", "")), "team_name": str(team.get("name", "")).upper()[:14],
                  "points": round(float(first["points"])), "wins": int(first.get("wins") or 0)}
        return top or None, leader
    except (KeyError, IndexError, TypeError, ValueError):
        return None, None


def constructors(payload):
    try:
        table = _standings_list(payload)
        if table is None:
            return None
        return tuple((int(row["position"]), str(row["Constructor"]["name"]).upper()[:14],
                      str(row["Constructor"]["constructorId"]), round(float(row["points"])),
                      int(row.get("wins") or 0)) for row in table["ConstructorStandings"][:3]) or None
    except (KeyError, IndexError, TypeError, ValueError):
        return None


class F1Provider(Provider):
    def __init__(self, context):
        self.context = context
        self.session = None
        self.cached = None
        self.cache_until = 0.0

    async def _json(self, url):
        async with self.session.get(url) as response:
            response.raise_for_status()
            return await response.json(content_type=None)

    async def _load(self):
        upcoming, last = await asyncio.gather(self._json(API), self._json(BASE + "last/results.json"),
                                              return_exceptions=True)
        if isinstance(upcoming, Exception):
            raise upcoming
        try:
            next_season = int(upcoming["MRData"]["RaceTable"].get("season") or 0)
        except (KeyError, TypeError, ValueError):
            next_season = 0
        race = normalize(upcoming, self.context.settings["timezone"])
        result = None if isinstance(last, Exception) else podium(last)
        # Name the season outright: once Jolpica rolls "current" over to a year with no
        # races, current standings come back empty but last season's are still there.
        season = (result or {}).get("season") or (next_season - 1 if next_season else 0)
        prefix = f"{ROOT}{season}/" if season else BASE
        drivers, teams = await asyncio.gather(self._json(prefix + "driverStandings.json"),
                                              self._json(prefix + "constructorStandings.json"),
                                              return_exceptions=True)
        top, leader = (None, None) if isinstance(drivers, Exception) else standings(drivers)
        # The season is over when nothing is scheduled, or what is scheduled is next year's.
        over = race is None or bool(season and race.get("season", season) > season)
        return {"next": race, "next_season": next_season or (season + 1 if season else 0),
                "last": result, "standings": top,
                "teams": None if isinstance(teams, Exception) else constructors(teams),
                "over": over, "champion": leader if over else None}

    async def fetch(self):
        now = time.monotonic()
        if now >= self.cache_until:
            if self.session is None or self.session.closed:
                self.session = aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=5),
                    headers={"User-Agent": "RackTicker/0.2 (+https://github.com/costamesatechsolutions/rackticker)"})
            try:
                data = await self._load()
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                # Jolpica allows 500 requests an hour: a failure waits two minutes.
                self.cache_until = now + 120
                if self.cached is None:
                    raise
                return Snapshot(self.cached, source="jolpica")
            self.cached = data
            self.cache_until = now + self.context.settings["refresh_seconds"]
        return Snapshot(self.cached, source="jolpica")

    async def close(self):
        if self.session is not None and not self.session.closed:
            await self.session.close()


def _fit_tiny(text, width):
    while text and tiny_width(text) > width:
        text = text[:-1].rstrip()
    return text


class F1Module(Module):
    name = "f1"

    def refresh_interval(self, context):
        return 1 / context.config["display"]["fps"]

    @staticmethod
    def _pages(data, now):
        history = ["flashback"] + (["titles"] if now.hour % 2 == 0 else [])
        if data.get("over"):
            return ((["champion"] if data.get("champion") else [])
                    + (["constructor"] if data.get("teams") else [])
                    + (["podium"] if data.get("last") else [])
                    + (["standings"] if data.get("standings") else [])
                    + history + ["next" if data.get("next") else "offseason"])
        return (["next"] + (["podium"] if data.get("last") else [])
                + (["standings"] if data.get("standings") else [])
                + (["teams"] if data.get("teams") else []) + history[:1])

    def hold(self, context):
        snap = context.snapshots.get(self.name)
        return (bool(snap and snap.data)
                and context.animation_time < len(self._pages(snap.data, context.now)) * PAGE_SECONDS)

    def render(self, context):
        snap = context.snapshots.get(self.name)
        if not snap or not snap.data:
            return missing("F1")
        data, t = snap.data, context.animation_time
        pages = self._pages(data, context.now)
        page = math.floor(t / PAGE_SECONDS)
        local = t - page * PAGE_SECONDS
        draw_page = lambda index, at: getattr(self, f"_{pages[index % len(pages)]}")(data, context, at)
        frame = draw_page(page, local)
        if page and len(pages) > 1 and local < .45:
            frame = transition(draw_page(page - 1, PAGE_SECONDS), frame, local / .45, "wipe")
        return stale_marker(frame, snap)

    @staticmethod
    def _header(frame, title, right):
        draw = ImageDraw.Draw(frame)
        draw.rectangle((0, 0, 12, 6), fill=F1_RED)
        draw_tiny(frame, "F1", 3, 1, WHITE)
        draw_tiny(frame, right, 128 - tiny_width(right), 1, MUTED)
        draw_tiny(frame, _fit_tiny(title, 128 - tiny_width(right) - 20), 16, 1, WHITE)

    @staticmethod
    def _gantry(draw, lit):
        for index in range(5):
            x = 2 + index * 11
            draw.rectangle((x - 1, 9, x + 8, 25), fill=(20, 20, 24))
            for y in (11, 18):
                on = index < lit
                draw.ellipse((x, y, x + 6, y + 6), fill=(255, 30, 20) if on else (54, 8, 8))
                if on:
                    draw.point((x + 2, y + 2), fill=(255, 200, 180))

    @staticmethod
    def _sparks(frame, context, local, x0, x1, y0, y1, count=5):
        if local > 1.0:
            draw = ImageDraw.Draw(frame)
            sparks = random.Random(math.floor(context.animation_time * 8))
            for _ in range(count):
                draw.point((sparks.randrange(x0, x1), sparks.randrange(y0, y1)), fill=GOLD)

    @staticmethod
    def _headline(frame, text, y, color, local):
        """The one big word: 2x smooth when it fits, sliding in from the left."""
        scale = 2 if text_width(text, 2) <= 124 else 1
        width = text_width(text, scale)
        x = (128 - width) // 2
        offset = round((1 - ease_out(local / .5)) * -(x + width))
        draw_text(frame, text, x + offset, y + (0 if scale == 2 else 4), color, scale=scale, smooth=scale == 2)

    @staticmethod
    def _detail(frame, color, text, y=24):
        """A team-colour chip and one 5x7 line, centred."""
        width = text_width(text) + 6
        x = (128 - width) // 2
        ImageDraw.Draw(frame).rectangle((x, y, x + 2, y + 6), fill=color)
        draw_text(frame, text, x + 6, y, WHITE)

    def _next(self, data, context, local):
        frame = new_frame()
        draw = ImageDraw.Draw(frame)
        race = data["next"]
        self._header(frame, race["race"], f"ROUND {race['round']}")
        seconds = (race["start"] - context.now).total_seconds()
        racing = -7200 < seconds <= 0
        cycle = context.animation_time % 6
        self._gantry(draw, 0 if racing or cycle >= 4.2 else min(5, math.floor(cycle / .55)))
        if racing:
            label, value, color = "LIGHTS OUT", "RACE ON", GREEN if math.floor(context.animation_time * 2) % 2 else WHITE
        elif seconds > 0:
            days, rest = divmod(int(seconds), 86400)
            hours, rest = divmod(rest, 3600)
            minutes, secs = divmod(rest, 60)
            label = "LIGHTS OUT IN"
            value = f"{days}D {hours:02d}H {minutes:02d}M" if days else f"{hours:02d}:{minutes:02d}:{secs:02d}"
            color = WHITE
        else:
            label, value, color = "CHEQUERED", "FINISHED", MUTED
        draw_tiny(frame, label, 62, 11, GOLD)
        draw_text(frame, value, 62, 18, color)
        upcoming = next(((name, moment) for name, moment in race["sessions"] if moment > context.now), None)
        zone = context.now.tzinfo
        line = f"{upcoming[0]} {local_clock(upcoming[1], zone)}" if upcoming else race["circuit"]
        if race.get("locality"):
            line = f"{line}  {race['locality']}"
        draw_tiny(frame, _fit_tiny(line, 128), 0, 27, MUTED)
        return frame

    def _offseason(self, data, context, local):
        """No calendar yet: the gantry sits dark and says so, rather than inventing a date."""
        frame = new_frame()
        draw = ImageDraw.Draw(frame)
        season = data.get("next_season") or context.now.year + 1
        self._header(frame, "OFF-SEASON", str(season))
        # One slow red sweep across the gantry, like the cars are sitting on the grid.
        sweep = (context.animation_time % 3) / 3
        self._gantry(draw, 0)
        lamp = min(4, math.floor(sweep * 7))
        if sweep < 5 / 7:
            x = 2 + lamp * 11
            for y in (11, 18):
                draw.ellipse((x, y, x + 6, y + 6), fill=(150, 20, 14))
        draw_tiny(frame, f"{season} SEASON", 62, 11, GOLD)
        draw_text(frame, "DATES TBA", 62, 18, WHITE)
        draw_tiny(frame, "CALENDAR NOT POSTED YET", 0, 27, MUTED)
        return frame

    def _champion(self, data, context, local):
        frame = new_frame()
        champ = data["champion"]
        self._header(frame, "WORLD CHAMPION", str(champ["season"]))
        self._headline(frame, champ["name"], 9, GOLD, local)
        wins = f"{champ['wins']} WIN" + ("" if champ["wins"] == 1 else "S")
        self._detail(frame, team_color(champ["team"]), f"{champ['points']} PTS  {wins}")
        self._sparks(frame, context, local, 4, 124, 8, 23)
        return frame

    def _constructor(self, data, context, local):
        frame = new_frame()
        _, name, team, points, wins = data["teams"][0]
        season = (data.get("champion") or {}).get("season") or (data.get("last") or {}).get("season") or ""
        self._header(frame, "CONSTRUCTORS CHAMPION", str(season))
        self._headline(frame, name, 9, team_color(team), local)
        self._detail(frame, team_color(team), f"{points} PTS  {wins} WIN" + ("" if wins == 1 else "S"))
        return frame

    def _podium(self, data, context, local):
        frame = new_frame()
        draw = ImageDraw.Draw(frame)
        last = data["last"]
        self._header(frame, last["race"], "FINALE" if data.get("over") else "RESULT")
        for order, (index, x, top) in enumerate(((2, 85, 24), (1, 5, 20), (0, 45, 16))):
            code, team = last["podium"][index]
            color = team_color(team)
            rise = ease_out((local - order * .25) / .6)
            block_top = 31 - round((31 - top) * rise)
            draw.rectangle((x, block_top, x + 37, 31), fill=dim(color, .5))
            draw.rectangle((x, block_top, x + 37, block_top), fill=color)
            place = str(index + 1)
            if 31 - block_top >= 7:
                draw_tiny(frame, place, x + 19 - tiny_width(place) // 2, block_top + 2, WHITE)
            if rise > .98:
                draw_text(frame, code, x + 19 - text_width(code) // 2, top - 8, GOLD if index == 0 else WHITE)
        if local > 1.4:
            self._sparks(frame, context, local, 44, 84, 7, 15, 4)
        return frame

    def _table(self, frame, rows, local):
        """Three rows: position, team chip, label, value, and a bar against the leader."""
        draw = ImageDraw.Draw(frame)
        leader = max(1, rows[0][3])
        start = max(text_width(row[1]) for row in rows[:3]) + 13
        for index, (position, label, color, value) in enumerate(rows[:3]):
            y = 9 + index * 8
            draw_tiny(frame, str(position), 0, y + 1, MUTED)
            draw.rectangle((5, y, 6, y + 6), fill=color)
            draw_text(frame, label, 9, y, WHITE)
            text = str(value)
            draw_text(frame, text, 128 - text_width(text), y, GOLD if index == 0 else WHITE)
            limit = 128 - text_width(text) - 4
            length = round((limit - start) * value / leader * ease_out((local - index * .15) / .8))
            if length > 0:
                draw.rectangle((start, y + 2, start + length, y + 4), fill=color)

    def _standings(self, data, context, local):
        frame = new_frame()
        self._header(frame, "DRIVERS", "FINAL" if data.get("over") else "STANDINGS")
        self._table(frame, [(pos, code, team_color(team), pts) for pos, code, team, pts in data["standings"]], local)
        return frame

    def _teams(self, data, context, local):
        frame = new_frame()
        self._header(frame, "CONSTRUCTORS", "STANDINGS")
        self._table(frame, [(pos, name, team_color(team), pts) for pos, name, team, pts, _ in data["teams"]], local)
        return frame

    def _titles(self, data, context, local):
        frame = new_frame()
        self._header(frame, "MOST WORLD TITLES", "ALL TIME")
        board = title_counts(champions(data.get("champion")))[:3]
        rows, position = [], 0
        for index, (total, _, name, team) in enumerate(board):
            if index == 0 or total != board[index - 1][0]:
                position = index + 1  # equal counts share a place
            rows.append((position, name, team_color(team), total))
        self._table(frame, rows, local)
        return frame

    def _flashback(self, data, context, local):
        """A past champion, a different one every hour, the round anniversaries first."""
        frame = new_frame()
        rows = champions(data.get("champion"))
        year_now = context.now.year
        jubilee = [row for row in rows if (year_now - row[0]) in (10, 20, 25, 30, 40, 50, 60, 70, 75)]
        pool = jubilee + rows
        pick = pool[(context.now.timetuple().tm_yday * 24 + context.now.hour) % len(pool)]
        year, name, team = pick
        ago = year_now - year
        self._header(frame, f"{ago} YEARS AGO" if ago > 1 else "FLASHBACK", str(year))
        self._headline(frame, name, 9, WHITE, local)
        titles = sum(1 for row in rows if row[1] == name)
        nth = sum(1 for row in rows if row[1] == name and row[0] <= year)
        suffix = f"  {nth} OF {titles}" if titles > 1 else ""
        line = f"{team}{suffix}"
        if text_width(line) + 6 > 128:
            line = team
        self._detail(frame, team_color(team), line)
        return frame


def validate(settings):
    timezone_name = settings.get("timezone")
    if not isinstance(timezone_name, str):
        raise ValueError("timezone must be an IANA timezone name")
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("timezone must be an IANA timezone name") from exc
    refresh = settings.get("refresh_seconds")
    if isinstance(refresh, bool) or not isinstance(refresh, (int, float)) or not 300 <= refresh <= 3600:
        raise ValueError("refresh_seconds must be 300–3600")


plugin = Plugin("f1", "Formula 1", module=F1Module, provider=F1Provider,
                defaults={"timezone": "America/Los_Angeles", "refresh_seconds": 900},
                validate_settings=validate,
    ui={"timezone": {"advanced": True, "label": "Time zone"}, "refresh_seconds": {"advanced": True}})
