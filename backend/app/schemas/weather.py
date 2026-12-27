"""Pydantic schemas for Open-Meteo weather lookup and forecast results."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class DailyForecastSummary(BaseModel):
    """Structured daily forecast computed in the target location's timezone."""

    date: str
    weather_code: int | None = None
    condition: str
    temp_min_c: float | None = None
    temp_max_c: float | None = None
    precipitation_sum_mm: float | None = None
    precipitation_probability_max_pct: int | None = None


class WeatherResponse(BaseModel):
    """Structured, factual weather snapshot returned by the ``get_weather`` MCP tool."""

    city: str
    country: str | None = None
    latitude: float
    longitude: float
    timezone: str
    observed_at: str | None = None
    temperature_c: float
    apparent_temperature_c: float | None = None
    weather_code: int | None = None
    condition: str
    precipitation_mm: float | None = None
    rain_mm: float | None = None
    wind_speed_kmh: float | None = None
    humidity_pct: int | None = None
    today_summary: DailyForecastSummary | None = None
    tomorrow_summary: DailyForecastSummary | None = None
    forecast_summary: str | None = None
    source: Literal["open-meteo"] = "open-meteo"
    trust_level: Literal["untrusted_external_data"] = "untrusted_external_data"
    units: dict[str, str] = Field(
        default_factory=lambda: {
            "temperature": "°C",
            "precipitation": "mm",
            "wind_speed": "km/h",
            "humidity": "%",
        }
    )
