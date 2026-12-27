"""Free Open-Meteo Geocoding & Forecast service (no API key required).

Guarantees:
- Uses async ``httpx.AsyncClient`` with strict connect/read timeouts.
- Validates city input and rejects blank/control-character strings cleanly.
- Resolves ``today`` and ``tomorrow`` strictly using the target location's
  IANA timezone returned by Open-Meteo (never relying on raw array indices).
- Never fabricates weather data; raises typed ``AppError`` on unknown cities,
  timeouts, upstream failures, or malformed responses so callers fail gracefully.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from app.core.cities import normalize_city
from app.core.errors import AppError
from app.schemas.weather import DailyForecastSummary, WeatherResponse

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=8.0, write=5.0, pool=5.0)
MAX_CITY_LENGTH = 80

# WMO weather interpretation codes published by Open-Meteo.
WMO_WEATHER_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Foggy",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


def describe_wmo_code(code: int | None) -> str:
    """Map an Open-Meteo WMO integer weather code to a human-readable condition."""
    if code is None:
        return "Unknown condition"
    return WMO_WEATHER_CODES.get(code, f"Weather code {code}")


def _validate_city_name(raw_city: str | None) -> str:
    if raw_city is None:
        raise AppError("INVALID_CITY", "A city name is required for weather lookup.", status_code=400)
    # Reject control characters (including \n, \r, \t, NUL) before collapsing whitespace.
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_city):
        raise AppError("INVALID_CITY", "City name contains invalid characters.", status_code=400)
    cleaned = " ".join(raw_city.strip().split())
    if not cleaned:
        raise AppError("INVALID_CITY", "City name cannot be empty.", status_code=400)
    if len(cleaned) > MAX_CITY_LENGTH:
        raise AppError(
            "INVALID_CITY",
            f"City name must be {MAX_CITY_LENGTH} characters or fewer.",
            status_code=400,
        )
    try:
        return normalize_city(cleaned)
    except ValueError as exc:
        raise AppError("INVALID_CITY", str(exc), status_code=400) from exc


def _safe_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _safe_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _daily_item(daily: dict[str, Any], target_date: str) -> DailyForecastSummary | None:
    times = daily.get("time")
    if not isinstance(times, list):
        return None
    try:
        idx = times.index(target_date)
    except ValueError:
        return None

    def _at(key: str) -> Any:
        arr = daily.get(key)
        if isinstance(arr, list) and idx < len(arr):
            return arr[idx]
        return None

    code = _safe_int(_at("weather_code"))
    return DailyForecastSummary(
        date=target_date,
        weather_code=code,
        condition=describe_wmo_code(code),
        temp_min_c=_safe_float(_at("temperature_2m_min")),
        temp_max_c=_safe_float(_at("temperature_2m_max")),
        precipitation_sum_mm=_safe_float(_at("precipitation_sum")),
        precipitation_probability_max_pct=_safe_int(_at("precipitation_probability_max")),
    )


def _location_today_tomorrow(tz_name: str, now_utc: datetime | None = None) -> tuple[str, str]:
    ref_utc = now_utc or datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        tz = timezone.utc
    local_date = ref_utc.astimezone(tz).date()
    return local_date.isoformat(), (local_date + timedelta(days=1)).isoformat()


def _build_forecast_summary(
    city: str,
    condition: str,
    temperature_c: float,
    tomorrow: DailyForecastSummary | None,
) -> str:
    parts = [f"Currently {condition.lower()} at {temperature_c:.1f}°C in {city}."]
    if tomorrow is not None:
        rng = ""
        if tomorrow.temp_min_c is not None and tomorrow.temp_max_c is not None:
            rng = f" ({tomorrow.temp_min_c:.1f}–{tomorrow.temp_max_c:.1f}°C)"
        rain_part = ""
        if tomorrow.precipitation_probability_max_pct is not None:
            rain_part = f", max rain chance {tomorrow.precipitation_probability_max_pct}%"
        elif tomorrow.precipitation_sum_mm is not None:
            rain_part = f", precipitation {tomorrow.precipitation_sum_mm:.1f} mm"
        parts.append(f"Tomorrow ({tomorrow.date}): {tomorrow.condition.lower()}{rng}{rain_part}.")
    return " ".join(parts)


async def fetch_weather(
    city: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    now_utc: datetime | None = None,
) -> WeatherResponse:
    """Resolve ``city`` via Open-Meteo Geocoding and fetch current + tomorrow's forecast."""
    query_city = _validate_city_name(city)
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)

    try:
        # 1. Geocode city -> coordinates
        try:
            geo_resp = await client.get(
                GEOCODING_URL,
                params={
                    "name": query_city,
                    "count": 1,
                    "language": "en",
                    "format": "json",
                },
            )
            geo_resp.raise_for_status()
            geo_data = geo_resp.json()
        except httpx.TimeoutException as exc:
            raise AppError(
                "WEATHER_TIMEOUT",
                "Weather service timed out while looking up the city. You can still search restaurants normally.",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            raise AppError(
                "WEATHER_UNAVAILABLE",
                "Weather service is temporarily unavailable. You can still search restaurants normally.",
                status_code=503,
            ) from exc
        except ValueError as exc:
            raise AppError(
                "WEATHER_INVALID_RESPONSE",
                "Weather service returned malformed location data.",
                status_code=502,
            ) from exc

        if not isinstance(geo_data, dict):
            raise AppError(
                "WEATHER_INVALID_RESPONSE",
                "Weather service returned malformed location data.",
                status_code=502,
            )

        results = geo_data.get("results")
        if not isinstance(results, list) or not results:
            raise AppError(
                "LOCATION_NOT_FOUND",
                f"Could not find weather location '{query_city}'. Please check the city name.",
                status_code=404,
            )

        place = results[0]
        if not isinstance(place, dict):
            raise AppError(
                "WEATHER_INVALID_RESPONSE",
                "Weather service returned malformed location entry.",
                status_code=502,
            )

        lat = _safe_float(place.get("latitude"))
        lng = _safe_float(place.get("longitude"))
        if lat is None or lng is None:
            raise AppError(
                "WEATHER_INVALID_RESPONSE",
                "Weather service did not return valid coordinates for this city.",
                status_code=502,
            )

        resolved_city = str(place.get("name") or query_city)
        country = str(place["country"]) if place.get("country") else None
        place_tz = str(place.get("timezone") or "auto")

        # 2. Fetch current conditions + daily forecast (3 days so timezone tomorrow is always present)
        try:
            fc_resp = await client.get(
                FORECAST_URL,
                params={
                    "latitude": lat,
                    "longitude": lng,
                    "current": (
                        "temperature_2m,apparent_temperature,relative_humidity_2m,"
                        "precipitation,rain,weather_code,wind_speed_10m"
                    ),
                    "daily": (
                        "weather_code,temperature_2m_max,temperature_2m_min,"
                        "precipitation_sum,precipitation_probability_max"
                    ),
                    "timezone": place_tz,
                    "forecast_days": 3,
                },
            )
            fc_resp.raise_for_status()
            fc_data = fc_resp.json()
        except httpx.TimeoutException as exc:
            raise AppError(
                "WEATHER_TIMEOUT",
                "Weather service timed out while fetching forecast data. You can still search restaurants normally.",
                status_code=504,
            ) from exc
        except httpx.HTTPError as exc:
            raise AppError(
                "WEATHER_UNAVAILABLE",
                "Weather service is temporarily unavailable. You can still search restaurants normally.",
                status_code=503,
            ) from exc
        except ValueError as exc:
            raise AppError(
                "WEATHER_INVALID_RESPONSE",
                "Weather service returned malformed forecast data.",
                status_code=502,
            ) from exc

        if not isinstance(fc_data, dict):
            raise AppError(
                "WEATHER_INVALID_RESPONSE",
                "Weather service returned malformed forecast data.",
                status_code=502,
            )

        current = fc_data.get("current")
        if not isinstance(current, dict):
            raise AppError(
                "WEATHER_INVALID_RESPONSE",
                "Weather service did not return current weather measurements.",
                status_code=502,
            )

        temp_c = _safe_float(current.get("temperature_2m"))
        if temp_c is None:
            raise AppError(
                "WEATHER_INVALID_RESPONSE",
                "Weather service did not return a valid temperature reading.",
                status_code=502,
            )

        resolved_tz = str(fc_data.get("timezone") or (place_tz if place_tz != "auto" else "UTC"))
        wmo_code = _safe_int(current.get("weather_code"))
        condition = describe_wmo_code(wmo_code)

        daily = fc_data.get("daily")
        today_summary: DailyForecastSummary | None = None
        tomorrow_summary: DailyForecastSummary | None = None
        if isinstance(daily, dict):
            today_str, tomorrow_str = _location_today_tomorrow(resolved_tz, now_utc=now_utc)
            today_summary = _daily_item(daily, today_str)
            tomorrow_summary = _daily_item(daily, tomorrow_str)

        return WeatherResponse(
            city=resolved_city,
            country=country,
            latitude=lat,
            longitude=lng,
            timezone=resolved_tz,
            observed_at=str(current["time"]) if current.get("time") else None,
            temperature_c=temp_c,
            apparent_temperature_c=_safe_float(current.get("apparent_temperature")),
            weather_code=wmo_code,
            condition=condition,
            precipitation_mm=_safe_float(current.get("precipitation")),
            rain_mm=_safe_float(current.get("rain")),
            wind_speed_kmh=_safe_float(current.get("wind_speed_10m")),
            humidity_pct=_safe_int(current.get("relative_humidity_2m")),
            today_summary=today_summary,
            tomorrow_summary=tomorrow_summary,
            forecast_summary=_build_forecast_summary(
                resolved_city, condition, temp_c, tomorrow_summary
            ),
        )
    finally:
        if owns_client:
            await client.aclose()
