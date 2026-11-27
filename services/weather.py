"""Fetch daily weather and marine forecasts independently from Open-Meteo."""

from datetime import date, datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

import requests
import streamlit as st

from config import WEATHER_CACHE_TTL

FORECAST_RETRY_SECONDS = 30
SYDNEY_TZ = ZoneInfo("Australia/Sydney")
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"
MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
WEATHER_FIELDS = {
    "temp": "temperature_2m_max",
    "temp_min": "temperature_2m_min",
    "wind": "wind_speed_10m_max",
    "wind_direction": "wind_direction_10m_dominant",
    "rain_prob": "precipitation_probability_max",
    "precipitation": "precipitation_sum",
    "uv": "uv_index_max",
}
MARINE_FIELDS = {
    "wave": "wave_height_max",
    "swell_height": "swell_wave_height_max",
    "swell_direction": "swell_wave_direction_dominant",
    "swell_period": "swell_wave_period_max",
}
# A brief cooldown prevents a network outage from blocking on every spot.
_retry_after = {}


def _round_coord(val: float, precision: float = 0.05) -> float:
    return round(val / precision) * precision


@st.cache_data(ttl=WEATHER_CACHE_TTL, show_spinner=False)
def _fetch_daily(url: str, lat: float, lon: float, first_day: date) -> dict:
    if monotonic() < _retry_after.get(url, 0):
        raise RuntimeError("Open-Meteo connection is temporarily unavailable")

    fields = WEATHER_FIELDS if url == WEATHER_URL else MARINE_FIELDS
    try:
        response = requests.get(
            url,
            params={
                "latitude": lat,
                "longitude": lon,
                "daily": ",".join(fields.values()),
                "timezone": "Australia/Sydney",
                "forecast_days": 3,
            },
            timeout=(10, 12),
        )
    except (requests.ConnectionError, requests.Timeout):
        _retry_after[url] = monotonic() + FORECAST_RETRY_SECONDS
        raise

    if response.status_code == 429 or response.status_code >= 500:
        _retry_after[url] = monotonic() + FORECAST_RETRY_SECONDS
    response.raise_for_status()

    data = response.json()
    if data.get("error"):
        raise RuntimeError(data.get("reason") or "Open-Meteo returned an error")
    daily = data.get("daily") or {}
    dates = [(first_day + timedelta(days=i)).isoformat() for i in range(3)]
    if daily.get("time") != dates:
        raise RuntimeError("Open-Meteo returned unexpected forecast dates")

    values = {}
    for key, field in fields.items():
        rows = daily.get(field)
        if not isinstance(rows, list) or len(rows) != len(dates):
            raise RuntimeError(f"Open-Meteo omitted {field}")
        values[key] = rows
    if url == WEATHER_URL and any(
        value is None for key in ("temp", "temp_min", "wind") for value in values[key]
    ):
        raise RuntimeError("Open-Meteo omitted temperature or wind")
    return values


@st.cache_data(ttl=FORECAST_RETRY_SECONDS, show_spinner=False)
def _fetch_forecast(lat: float, lon: float, first_day: date) -> dict:
    weather, marine, errors = {}, {}, {}
    try:
        weather = _fetch_daily(WEATHER_URL, lat, lon, first_day)
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        errors["weather"] = str(exc)

    try:
        marine = _fetch_daily(MARINE_URL, lat, lon, first_day)
        if all(v is None for v in marine["swell_height"]):
            marine = _fetch_daily(MARINE_URL, -33.9, 151.3, first_day)
        if any(v is None for v in marine["swell_height"]):
            errors["marine"] = "Open-Meteo omitted swell height"
    except (requests.RequestException, ValueError, RuntimeError) as exc:
        errors["marine"] = str(exc)

    days = [
        {
            "date": (first_day + timedelta(days=i)).isoformat(),
            **{key: weather[key][i] if key in weather else None for key in WEATHER_FIELDS},
            **{key: marine[key][i] if key in marine else None for key in MARINE_FIELDS},
        }
        for i in range(3)
    ]
    return {"success": not errors, "days": days, "errors": errors}


def get_marine_forecast(lat: float, lon: float) -> dict:
    today = datetime.now(SYDNEY_TZ).date()
    return _fetch_forecast(_round_coord(lat), _round_coord(lon), today)
