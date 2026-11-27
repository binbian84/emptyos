"""Weather — current conditions, forecast, history.

Fallback chain (first success wins):
  1. OpenWeatherMap   — rich data, requires api_key in [apps.weather].
  2. Open-Meteo       — keyless, requires location.latitude/longitude in global settings.
  3. wttr.in          — keyless, always-on coarse one-liner. Configure with
                        [apps.weather] base_url = "https://wttr.in/?format=3".

Configure via ``emptyos.toml``::

    [apps.weather]
    api_key = ""                           # OpenWeatherMap key (optional)
    city    = ""                           # city name if using OWM without lat/lng
    units   = "metric"                     # "metric" | "imperial"
    base_url = "https://wttr.in/?format=3" # wttr.in fallback endpoint
    cache_ttl_seconds = 600

Location for the keyless Open-Meteo path comes from global settings
(``location.latitude``, ``location.longitude``) so other apps can share it. The
page sets it by place name: ``/api/places`` searches through the geocode app and
``/api/location`` saves the pick (its display name is kept in data/ beside the
coordinates it names). ``weather.units`` (metric | imperial) is a declared
setting, editable from the ⚙ panel.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
import urllib.request
from datetime import UTC, date, datetime, timedelta

import aiohttp

from emptyos.sdk import BaseApp, atomic_write_text, cli_command, scheduled, web_route


class WeatherApp(BaseApp):
    _OPEN_METEO_CODES = {
        0: "Clear",
        1: "Mostly clear",
        2: "Partly cloudy",
        3: "Overcast",
        45: "Fog",
        48: "Rime fog",
        51: "Light drizzle",
        53: "Drizzle",
        55: "Heavy drizzle",
        61: "Light rain",
        63: "Rain",
        65: "Heavy rain",
        71: "Light snow",
        73: "Snow",
        75: "Heavy snow",
        80: "Light showers",
        81: "Showers",
        82: "Heavy showers",
        95: "Thunderstorm",
    }

    _open_meteo_cache_loc: tuple | None = None

    async def setup(self):
        self._wttr_cache: str | None = None
        self._wttr_cache_at: float = 0.0
        self._open_meteo_cache: dict | None = None
        self._open_meteo_cache_at: float = 0.0
        self._open_meteo_cache_loc: tuple | None = None  # the place that cache is for

    # ── persisted cache (rich OWM payload) ─────────────────────

    def _cache_file(self):
        return self.data_dir / "weather_cache.json"

    def _load_cache(self) -> dict:
        path = self._cache_file()
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _save_cache(self, data: dict):
        self._cache_file().write_text(
            json.dumps(data, indent=2, default=str, ensure_ascii=False), encoding="utf-8"
        )

    def _history_file(self):
        return self.data_dir / "weather_history.json"

    def _load_history(self) -> list[dict]:
        path = self._history_file()
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                return []
        return []

    def _save_history(self, data: list[dict]):
        self._history_file().write_text(
            json.dumps(data, indent=2, default=str, ensure_ascii=False), encoding="utf-8"
        )

    # ── config ─────────────────────────────────────────────────

    def _units(self) -> str:
        """metric | imperial — the ⚙ setting first, then [apps.weather] units."""
        units = str(self.setting_or_config("weather.units", "metric", config_key="units") or "")
        return "imperial" if units.strip().lower() == "imperial" else "metric"

    # The place name the picker saved, stored WITH the coordinates it names. The
    # shared location has other writers (/settings, `eos init`), so a label is
    # shown only while the coordinates still match; otherwise it would name a
    # place the weather is not for.
    def _label_file(self):
        return self.data_dir / "location_label.json"

    def _location_label(self) -> str:
        try:
            saved = json.loads(self._label_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        if not isinstance(saved, dict):
            return ""
        lat, lng, _ = self._global_location()
        if not lat or not lng:
            return ""
        try:
            same = (round(float(lat), 4), round(float(lng), 4)) == (
                round(float(saved.get("lat")), 4), round(float(saved.get("lon")), 4))
        except (TypeError, ValueError):
            return ""
        return str(saved.get("label") or "").strip() if same else ""

    def _owm_config(self) -> dict:
        return {
            "api_key": self.app_config("api_key", "") or "",
            "city": self.app_config("city", "") or "",
            "units": self._units(),
            "lat": self.app_config("lat", "") or "",
            "lon": self.app_config("lon", "") or "",
        }

    def _wttr_config(self) -> tuple[str, int]:
        url = self.app_config("base_url", "https://wttr.in/?format=3") or ""
        ttl = int(self.app_config("cache_ttl_seconds", 600) or 600)
        return url, ttl

    def _global_location(self) -> tuple[str, str, str]:
        try:
            settings = self.require("settings")
        except Exception:
            return "", "", "UTC"
        lat = settings.get("location.latitude", "")
        lng = settings.get("location.longitude", "")
        tz = settings.get("location.timezone", "UTC") or "UTC"
        lat = "" if lat is None else str(lat).strip()
        lng = "" if lng is None else str(lng).strip()
        # 0 alone is a real place (the equator, Greenwich); the 0,0 pair is the
        # settings form's untouched default, so it still means "no location".
        try:
            if float(lat) == 0 and float(lng) == 0:
                return "", "", str(tz)
        except ValueError:
            pass
        return lat, lng, str(tz)

    def _code_to_emoji(self, code: int) -> str:
        if code == 0:
            return "☀️"
        if code < 3:
            return "🌤️"
        if code < 50:
            return "☁️"
        if code < 70:
            return "🌧️"
        if code < 80:
            return "❄️"
        return "⛈️"

    # ── OWM fetch ──────────────────────────────────────────────

    async def _fetch_owm(self) -> dict | None:
        cfg = self._owm_config()
        api_key = cfg["api_key"]
        if not api_key:
            return None

        units = cfg["units"]
        params = {"appid": api_key, "units": units}

        if cfg["lat"] and cfg["lon"]:
            params["lat"] = cfg["lat"]
            params["lon"] = cfg["lon"]
        elif cfg["city"]:
            params["q"] = cfg["city"]
        else:
            # Fall back to global location settings
            lat, lng, _ = self._global_location()
            if lat and lng:
                params["lat"] = lat
                params["lon"] = lng
            else:
                return None

        try:
            # Bounded: the location route awaits this, and aiohttp's default is 300 s.
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                weather_url = "https://api.openweathermap.org/data/2.5/weather"
                forecast_url = "https://api.openweathermap.org/data/2.5/forecast"
                resp_w, resp_f = await asyncio.gather(
                    session.get(weather_url, params=params),
                    session.get(forecast_url, params=params),
                )
                async with resp_w, resp_f:
                    if resp_w.status != 200:
                        return None
                    current = await resp_w.json()
                    forecast_data = await resp_f.json() if resp_f.status == 200 else {}
        except Exception:
            return None

        unit_label = "C" if units == "metric" else "F"
        speed_label = "m/s" if units == "metric" else "mph"

        result = {
            "source": "openweathermap",
            "fetched_at": datetime.now(UTC).isoformat(),
            "city": current.get("name", cfg.get("city", "")),
            "country": current.get("sys", {}).get("country", ""),
            "condition": current.get("weather", [{}])[0].get("main", ""),
            "description": current.get("weather", [{}])[0].get("description", ""),
            "icon": current.get("weather", [{}])[0].get("icon", ""),
            "temp": current.get("main", {}).get("temp"),
            "feels_like": current.get("main", {}).get("feels_like"),
            "temp_min": current.get("main", {}).get("temp_min"),
            "temp_max": current.get("main", {}).get("temp_max"),
            "humidity": current.get("main", {}).get("humidity"),
            "wind_speed": current.get("wind", {}).get("speed"),
            "unit": unit_label,
            "speed_unit": speed_label,
            "units": units,
            "sunrise": current.get("sys", {}).get("sunrise"),
            "sunset": current.get("sys", {}).get("sunset"),
        }
        # OWM's `timezone` is the place's UTC offset in seconds; key history by
        # that day, as the Open-Meteo path does, so the two never disagree.
        tz_shift = current.get("timezone")
        if isinstance(tz_shift, (int, float)) and not isinstance(tz_shift, bool):
            result["local_date"] = (
                datetime.now(UTC) + timedelta(seconds=tz_shift)).date().isoformat()

        forecast_list = forecast_data.get("list", [])[:8]
        result["forecast"] = [
            {
                "dt": f.get("dt_txt", ""),
                "temp": f.get("main", {}).get("temp"),
                "condition": f.get("weather", [{}])[0].get("main", ""),
                "description": f.get("weather", [{}])[0].get("description", ""),
                "icon": f.get("weather", [{}])[0].get("icon", ""),
                "pop": f.get("pop", 0),
            }
            for f in forecast_list
        ]

        self._save_cache(result)
        self._append_history(result)
        await self.emit(
            "weather:updated",
            {
                "city": result["city"],
                "temp": result["temp"],
                "condition": result["condition"],
                "source": "openweathermap",
            },
        )
        return result

    def _append_history(self, result: dict):
        if result.get("temp") is None:
            return
        history = self._load_history()
        # The forecast location's own day when known (Open-Meteo), so a far-away
        # place's daily high/low lands under its date, not the server's.
        today_key = result.get("local_date") or date.today().isoformat()
        history = [h for h in history if h.get("date") != today_key]
        history.append(
            {
                "date": today_key,
                "temp": result.get("temp"),
                "temp_min": result.get("temp_min"),
                "temp_max": result.get("temp_max"),
                "condition": result.get("condition"),
                "humidity": result.get("humidity"),
                # Units are recorded so the chart never plots °C beside °F.
                "unit": result.get("unit"),
            }
        )
        # A place across the date line can write a date earlier than the last one.
        history.sort(key=lambda h: str(h.get("date") or ""))
        self._save_history(history[-90:])

    # ── Open-Meteo (keyless, needs location) ───────────────────

    _OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

    @classmethod
    def _open_meteo_params(cls, lat: str, lng: str, units: str) -> dict:
        params = {
            "latitude": lat,
            "longitude": lng,
            "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
            "weather_code,wind_speed_10m",
            "hourly": "temperature_2m,weather_code,precipitation_probability",
            "daily": "temperature_2m_max,temperature_2m_min,sunrise,sunset",
            "forecast_days": "2",
            # The forecast is about the place, so its clock is the place's own.
            "timezone": "auto",
            "timeformat": "unixtime",
        }
        if units == "imperial":
            params["temperature_unit"] = "fahrenheit"
            params["wind_speed_unit"] = "mph"
        else:
            params["wind_speed_unit"] = "ms"
        return params

    def _parse_open_meteo(
        self, payload: dict, *, units: str, label: str, now_epoch: float
    ) -> dict | None:
        """Shape an Open-Meteo forecast payload like the OWM result, so the page,
        hub chip, voice verb and history all read one shape. Pure — no I/O."""
        current = payload.get("current") or {}
        temp = current.get("temperature_2m")
        if not isinstance(temp, (int, float)) or isinstance(temp, bool) or not math.isfinite(temp):
            return None
        code = current.get("weather_code") or 0
        offset = payload.get("utc_offset_seconds") or 0

        def _num(v):
            return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

        def _first(daily: dict, key: str):
            vals = daily.get(key) or []
            return _num(vals[0]) if vals else None

        daily = payload.get("daily") or {}
        data = {
            "source": "open-meteo",
            "fetched_at": datetime.now(UTC).isoformat(),
            "city": label,
            "emoji": self._code_to_emoji(code),
            "temperature": round(temp),
            "temp": round(temp),
            "feels_like": _num(current.get("apparent_temperature")),
            "temp_min": _first(daily, "temperature_2m_min"),
            "temp_max": _first(daily, "temperature_2m_max"),
            "humidity": _num(current.get("relative_humidity_2m")),
            "wind_speed": _num(current.get("wind_speed_10m")),
            "unit": "F" if units == "imperial" else "C",
            "speed_unit": "mph" if units == "imperial" else "m/s",
            "units": units,
            "description": self._OPEN_METEO_CODES.get(code, ""),
            "condition": self._OPEN_METEO_CODES.get(code, ""),
            "sunrise": _first(daily, "sunrise"),
            "sunset": _first(daily, "sunset"),
        }

        # The location's own clock, so the page shows sunrise and the forecast
        # hours in one timezone (the browser's would differ for a far place).
        def _local(epoch):
            return datetime.fromtimestamp(epoch, UTC) + timedelta(seconds=offset)

        data["local_date"] = _local(now_epoch).date().isoformat()
        for key in ("sunrise", "sunset"):
            if data[key] is not None:
                data[f"{key}_local"] = _local(data[key]).strftime("%H:%M")

        # Next 24 hours in 3-hour steps, matching the OWM forecast's 8 entries.
        hourly = payload.get("hourly") or {}
        times = hourly.get("time") or []
        temps = hourly.get("temperature_2m") or []
        codes = hourly.get("weather_code") or []
        pops = hourly.get("precipitation_probability") or []
        start = next((i for i, t in enumerate(times) if _num(t) is not None and t >= now_epoch - 3600), None)
        forecast = []
        if start is not None:
            for i in range(start, min(len(times), start + 24), 3):
                t = _num(temps[i]) if i < len(temps) else None
                if t is None:
                    continue
                c = codes[i] if i < len(codes) and _num(codes[i]) is not None else 0
                p = _num(pops[i]) if i < len(pops) else None
                forecast.append({
                    "dt": _local(times[i]).strftime("%Y-%m-%d %H:%M:%S"),
                    "temp": t,
                    "condition": self._OPEN_METEO_CODES.get(c, ""),
                    "description": self._OPEN_METEO_CODES.get(c, ""),
                    "emoji": self._code_to_emoji(c),
                    "pop": (p / 100.0) if p is not None else 0,
                })
        data["forecast"] = forecast
        return data

    @staticmethod
    def _loc_key(lat, lng) -> tuple:
        """Coordinates compared as numbers, so -41.29 and "-41.29" are one place."""
        try:
            return (round(float(lat), 4), round(float(lng), 4))
        except (TypeError, ValueError):
            return (str(lat), str(lng))

    async def _fetch_open_meteo(self, *, force: bool = False, _retry: bool = True) -> dict | None:
        lat, lng, _ = self._global_location()
        if not lat or not lng:
            return None
        loc = self._loc_key(lat, lng)

        units = self._units()
        now = time.monotonic()
        cached = self._open_meteo_cache
        if (
            not force
            and cached
            and cached.get("units", "metric") == units
            and self._open_meteo_cache_loc == loc
            and (now - self._open_meteo_cache_at) < 1800
        ):
            return cached

        # Read the label with the coordinates, before the await: read after it,
        # a location saved mid-flight would stamp the new name on the old data.
        label = self._location_label()
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    self._OPEN_METEO_URL,
                    params=self._open_meteo_params(lat, lng, units),
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    payload = await resp.json()
        except Exception:
            return None
        if not isinstance(payload, dict):
            return None
        # The location moved while this request was out (a picker save racing a
        # scheduled tick): this reply is for the old place, so it must not
        # overwrite the cache, today's history or the event the new one wrote.
        # Answer for the place that is set now instead; returning None here would
        # read as "Open-Meteo is down" and let wttr.in overwrite the new place.
        now_loc = self._loc_key(*self._global_location()[:2])
        if now_loc != loc:
            if self._open_meteo_cache and self._open_meteo_cache_loc == now_loc:
                return self._open_meteo_cache
            return await self._fetch_open_meteo(force=True, _retry=False) if _retry else None

        data = self._parse_open_meteo(payload, units=units, label=label, now_epoch=time.time())
        if data is None:
            return None
        self._open_meteo_cache = data
        self._open_meteo_cache_at = now
        self._open_meteo_cache_loc = loc
        # Warm the persisted cache too, so get_current() (the sync assistant read)
        # and the hub hero chip work on a keyless deployment — previously only the
        # OWM path wrote weather_cache.json, leaving both empty without an API key.
        self._save_cache(data)
        # History and the update event used to be OWM-only, so a keyless install
        # never built a temperature history and never told listeners anything.
        self._append_history(data)
        await self.emit(
            "weather:updated",
            {"city": data["city"], "temp": data["temp"],
             "condition": data["condition"], "source": "open-meteo"},
        )
        return data

    # ── wttr.in (keyless, always-on coarse fallback) ───────────

    @staticmethod
    def _fetch_wttr_blocking(url: str) -> str | None:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/7.68.0"})
            with urllib.request.urlopen(req, timeout=3) as response:
                text = response.read().decode("utf-8", errors="replace").strip()
            return text or None
        except Exception:
            return None

    async def _fetch_wttr(self) -> str | None:
        url, ttl = self._wttr_config()
        if not url:
            return None
        now = time.monotonic()
        if self._wttr_cache and (now - self._wttr_cache_at) < ttl:
            return self._wttr_cache
        text = await asyncio.to_thread(self._fetch_wttr_blocking, url)
        if text:
            self._wttr_cache = text
            self._wttr_cache_at = now
        return self._wttr_cache

    # ── unified current() ──────────────────────────────────────

    async def current(self) -> dict:
        """Current weather with refresh + fallback chain. Callable via call_app."""
        # 1. OWM cache (<30 min) or refresh
        cache = self._load_cache()
        fetched = cache.get("fetched_at", "")
        # A cache written in other units is stale the moment the setting changes.
        if cache.get("units") and cache.get("units") != self._units():
            fetched = ""
        if fetched:
            try:
                fetched_dt = datetime.fromisoformat(fetched)
                age_min = (datetime.now(UTC) - fetched_dt).total_seconds() / 60
                if age_min < 30:
                    return cache
            except (ValueError, TypeError):
                pass
        owm = await self._fetch_owm()
        if owm:
            return owm
        # 2. Open-Meteo keyless
        open_meteo = await self._fetch_open_meteo()
        if open_meteo:
            return open_meteo
        # 3. Stale OWM cache if we have one
        if cache:
            cache["stale"] = True
            return cache
        # 4. wttr.in one-liner
        wttr = await self._fetch_wttr()
        if wttr:
            parts = wttr.split(":")
            val = parts[-1].strip() if len(parts) > 1 else wttr
            return {"source": "wttr.in", "description": val, "summary": wttr}
        return {}

    def get_current(self) -> dict:
        """Sync read from cache — for assistant integrations that can't await."""
        return self._load_cache() or {}

    async def voice_now(self) -> dict:
        """Voice verb — current conditions as speech + a stat-tile."""
        data = await self.current()
        if not data:
            return {"say": "I don't have weather set up yet — add a location or API key in settings.",
                    "link": {"text": "Open weather", "href": "/weather/"}}
        temp = data.get("temp", data.get("temperature"))
        unit = data.get("unit", "")
        desc = data.get("description") or data.get("condition") or ""
        city = data.get("city", "")
        say_bits = []
        if temp is not None:
            say_bits.append(f"{temp}°{unit}".strip("°"))
        if desc:
            say_bits.append(desc)
        say = (f"It's {', '.join(say_bits)}" + (f" in {city}" if city else "") + ".") if say_bits else "Weather is available."
        tiles = []
        if temp is not None:
            tiles.append({"label": "Temp", "value": f"{temp}°{unit}"})
        if desc:
            tiles.append({"label": "Conditions", "value": desc})
        if city:
            tiles.append({"label": "Location", "value": city})
        return {"say": say,
                "card": {"renderer": "stat-tile", "title": "Weather", "data": tiles} if tiles else None,
                "link": {"text": "Open weather", "href": "/weather/"}}

    # ── API routes ─────────────────────────────────────────────

    @web_route("GET", "/api/current")
    async def api_current(self, request):
        data = await self.current()
        if not data:
            return {
                "error": "No weather data. Set location.latitude/longitude in settings, "
                "or add an OpenWeatherMap API key in [apps.weather]."
            }
        return data

    @web_route("GET", "/api/forecast")
    async def api_forecast(self, request):
        cache = self._load_cache()
        return cache.get("forecast", [])

    async def _refresh_now(self) -> dict | None:
        """Force a fetch through the provider chain, bypassing the 30-min cache
        gate, and warm the persisted cache. Shared by /api/refresh and the
        scheduled tick. Returns None only when no provider is configured/reachable.
        """
        result = await self._fetch_owm()
        if result:
            return result
        open_meteo = await self._fetch_open_meteo(force=True)
        if open_meteo:
            return open_meteo
        wttr = await self._fetch_wttr()
        if wttr:
            data = {
                "source": "wttr.in",
                "summary": wttr,
                "description": wttr,
                "fetched_at": datetime.now(UTC).isoformat(),
            }
            self._save_cache(data)
            return data
        return None

    # ── Scheduled refresh (keeps the cache warm) ───────────────
    # Every 30 min — matches the cache TTL, so the hub hero chip is fresh on
    # first paint after an idle period instead of paying a live fetch on load.
    # A cheap no-op when nothing is configured (each fetch returns None). Cron
    # is interval-only, so the system-local-timezone scheduler quirk is moot.
    @scheduled("*/30 * * * *", id="weather:refresh")
    async def scheduled_refresh(self):
        try:
            await self._refresh_now()
        except Exception:
            pass

    @web_route("POST", "/api/refresh")
    async def api_refresh(self, request):
        result = await self._refresh_now()
        if result:
            return result
        return {"error": "Failed to fetch weather"}

    @web_route("GET", "/api/history")
    async def api_history(self, request):
        try:
            days = int(request.query_params.get("days", "30"))
        except (TypeError, ValueError):
            days = 30
        # History keeps 90 days; `[-0:]` would return all of it, so floor at 1.
        days = max(1, min(days, 90))
        history = self._load_history()
        return history[-days:]

    @web_route("GET", "/api/places")
    async def api_places(self, request):
        """Find a place by name for the location picker, via the geocode app."""
        q = (request.query_params.get("q") or "").strip()
        if not q:
            return {"places": []}
        found, err = await self.try_call_app("geocode", "lookup", address=q, limit=5)
        if err:
            return {"places": [], "error": "Place search is unavailable (the geocode app is off)."}
        places = []
        for it in found or []:
            if not isinstance(it, dict) or it.get("lat") is None or it.get("lon") is None:
                continue
            places.append({"name": it.get("display_name") or "", "lat": it["lat"], "lon": it["lon"]})
        return {"places": places}

    @staticmethod
    def _coerce_coord(value, limit: float) -> float | None:
        if isinstance(value, bool):
            return None
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) and -limit <= v <= limit else None

    @web_route("POST", "/api/location")
    async def api_location(self, request):
        """Save the shared location (location.latitude / .longitude) and a display
        name, then refresh. Every app that reads the global location sees it."""
        body = await self.safe_json(request)
        lat = self._coerce_coord(body.get("lat"), 90.0)
        lon = self._coerce_coord(body.get("lon"), 180.0)
        if lat is None or lon is None:
            return {"error": "lat must be within ±90 and lon within ±180"}
        label = str(body.get("label") or "").strip()[:120]
        settings = self.kernel.services.get_optional("settings")
        if settings is None:
            return {"error": "settings service unavailable"}
        settings.set("location.latitude", lat)
        settings.set("location.longitude", lon)
        try:
            atomic_write_text(
                self._label_file(),
                json.dumps({"lat": lat, "lon": lon, "label": label}, ensure_ascii=False),
            )
        except OSError:
            pass  # the label is cosmetic; the location itself is saved
        self._open_meteo_cache = None
        result = await self._refresh_now()
        out = {"ok": True, "lat": lat, "lon": lon, "label": label, "current": result or {}}
        cfg = self._owm_config()
        if cfg["api_key"] and (cfg["city"] or (cfg["lat"] and cfg["lon"])):
            # OWM wins the provider chain and has its own place in [apps.weather],
            # so this page will not move; say so instead of a plain success.
            out["note"] = ("Saved as the shared location, but this page uses the "
                           "OpenWeatherMap location set in the weather config.")
        return out

    @web_route("GET", "/api/config-status")
    async def api_config_status(self, request):
        cfg = self._owm_config()
        lat, lng, _ = self._global_location()
        has_location = bool(cfg["city"] or (cfg["lat"] and cfg["lon"]) or (lat and lng))
        return {
            "configured": bool(cfg["api_key"] and has_location) or has_location,
            "has_api_key": bool(cfg["api_key"]),
            "has_location": has_location,
            "city": cfg["city"],
            "location_label": self._location_label(),
            "units": cfg["units"],
            "wttr_enabled": bool(self._wttr_config()[0]),
        }

    # ── contributions ──────────────────────────────────────────

    async def assistant_context(self) -> str | None:
        data = await self.current()
        if not data:
            return None
        if data.get("temp") is not None:
            temp = data["temp"]
            desc = data.get("description") or data.get("condition") or ""
            unit = data.get("unit", "C")
            city = data.get("city", "")
            parts = [f"{round(temp)}°{unit}", desc]
            if city:
                parts.insert(0, city)
            return "Current Weather: " + ", ".join(p for p in parts if p)
        if data.get("summary"):
            return f"Current Weather: {data['summary']}"
        if data.get("description"):
            return f"Current Weather: {data['description']}"
        return None

    async def panel_hero_weather(self) -> dict | None:
        data = await self.current()
        if not data:
            return None
        if data.get("temp") is not None:
            desc = data.get("description") or data.get("condition") or ""
            # OWM uses 2-char icon codes; Open-Meteo path already ships an emoji.
            emoji = data.get("emoji")
            if not emoji:
                icon_code = str(data.get("icon") or "")
                emoji = self._owm_icon_to_emoji(icon_code)
            return {
                "emoji": emoji,
                "temperature": round(data["temp"])
                if isinstance(data["temp"], (int, float))
                else data["temp"],
                "unit": data.get("unit", "C"),
                "description": desc,
            }
        if data.get("summary"):
            return {"emoji": "☁️", "temperature": "", "unit": "", "description": data["summary"]}
        return None

    async def panel_weather(self) -> dict | None:
        """Compact stat tile fallback for dashboards that don't render hero-weather."""
        hero = await self.panel_hero_weather()
        if not hero:
            return None
        temp = hero.get("temperature")
        val = (
            f"{temp}°{hero.get('unit', '')}"
            if temp not in ("", None)
            else hero.get("description", "")
        )
        return self.stat_tile(
            hero.get("emoji") or "☁️", val, hero.get("description") or "weather", "/weather/"
        )

    @staticmethod
    def _owm_icon_to_emoji(code: str) -> str:
        # Tiny mapping; good-enough icon glyphs for the hub hero.
        first = (code or "")[:2]
        return {
            "01": "☀️",
            "02": "🌤️",
            "03": "☁️",
            "04": "☁️",
            "09": "🌧️",
            "10": "🌦️",
            "11": "⛈️",
            "13": "❄️",
            "50": "🌫️",
        }.get(first, "☁️")

    # ── CLI ─────────────────────────────────────────────────────

    @cli_command("weather", help="Show current weather")
    async def cmd_weather(self):
        data = await self.current()
        if not data:
            print("\n  No weather data. Configure location or an API key.\n")
            return
        if data.get("temp") is not None:
            unit = data.get("unit", "C")
            city = data.get("city") or ""
            desc = data.get("description") or data.get("condition") or ""
            print(f"\n  {city}: {round(data['temp'])}°{unit} ({desc})")
            if data.get("feels_like") is not None:
                print(
                    f"  Feels like {round(data['feels_like'])}°{unit}, "
                    f"Humidity {data.get('humidity', '?')}%"
                )
            if data.get("wind_speed") is not None:
                print(f"  Wind: {data.get('wind_speed')} {data.get('speed_unit', '')}")
            print()
        elif data.get("summary"):
            print(f"\n  {data['summary']}\n")
        else:
            print(f"\n  {data.get('description', '(no data)')}\n")
