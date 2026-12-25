"""Kickoff forecasts for outdoor games, from Open-Meteo (https://open-meteo.com, no key)."""

from datetime import UTC, datetime, timedelta

import httpx

URL = "https://api.open-meteo.com/v1/forecast"
GAME_HOURS = 4  # hourly forecasts to read, starting with the kickoff hour

# What counts as bad: enough to hurt passing or kicking. Cold alone doesn't.
BAD_WIND_MPH = 15
BAD_GUST_MPH = 30
BAD_RAIN_INCHES_PER_HOUR = 0.1
BAD_SNOW_INCHES = 0.5

# nflverse stadium_id -> latitude, longitude, for the NFL's outdoor stadiums.
STADIUMS = {
    "BAL00": (39.278, -76.623),
    "BOS00": (42.091, -71.264),
    "BUF00": (42.774, -78.787),
    "CAR00": (35.226, -80.853),
    "CHI98": (41.862, -87.617),
    "CIN00": (39.095, -84.516),
    "CLE00": (41.506, -81.700),
    "DEN00": (39.744, -105.020),
    "GNB00": (44.501, -88.062),
    "JAX00": (30.324, -81.637),
    "KAN00": (39.049, -94.484),
    "MIA00": (25.958, -80.239),
    "NAS00": (36.166, -86.771),
    "NYC01": (40.814, -74.074),
    "PHI00": (39.901, -75.168),
    "PIT00": (40.447, -80.016),
    "SEA00": (47.595, -122.332),
    "SFO01": (37.403, -121.970),
    "TAM00": (27.976, -82.503),
    "WAS00": (38.908, -76.865),
}


def _summary(hourly: dict, kickoff: datetime) -> dict | None:
    """The forecast during one game, or None if nothing about it is bad."""
    first = kickoff.astimezone(UTC).replace(minute=0, second=0, microsecond=0, tzinfo=None)
    start = hourly["time"].index(first.isoformat(timespec="minutes"))

    def during(name: str) -> list[float]:
        values = hourly[name][start : start + GAME_HOURS]
        if len(values) < GAME_HOURS or None in values:
            raise ValueError(f"incomplete forecast: {name}")
        return values

    wind, gusts = max(during("wind_speed_10m")), max(during("wind_gusts_10m"))
    rain, snow = during("rain"), sum(during("snowfall"))
    concerns = []
    if wind >= BAD_WIND_MPH or gusts >= BAD_GUST_MPH:
        concerns.append("wind")
    if max(rain) >= BAD_RAIN_INCHES_PER_HOUR:
        concerns.append("rain")
    if snow >= BAD_SNOW_INCHES:
        concerns.append("snow")
    if not concerns:
        return None
    return {
        "concerns": concerns,
        "wind_mph": round(wind),
        "gusts_mph": round(gusts),
        "rain_inches": round(sum(rain), 2),
        "snow_inches": round(snow, 1),
        "precipitation_chance_pct": max(during("precipitation_probability")),
        "kickoff_temperature_f": round(during("temperature_2m")[0]),
    }


def bad_weather(
    kickoffs: dict[str, tuple[str, datetime]], transport: httpx.BaseTransport | None = None
) -> dict[str, dict | None]:
    """Game ID -> its forecast if the weather looks bad, else None. One request for all games.

    kickoffs: game ID -> (stadium_id, kickoff). Every stadium must be in STADIUMS.
    Raises httpx.HTTPError, or ValueError, KeyError or TypeError for an unusable answer.
    """
    if not kickoffs:
        return {}
    places = [STADIUMS[stadium] for stadium, _ in kickoffs.values()]
    times = [kickoff.astimezone(UTC) for _, kickoff in kickoffs.values()]
    hour = "%Y-%m-%dT%H:00"
    with httpx.Client(timeout=5, transport=transport) as http:
        response = http.get(
            URL,
            params={
                "latitude": ",".join(str(latitude) for latitude, _ in places),
                "longitude": ",".join(str(longitude) for _, longitude in places),
                "hourly": "temperature_2m,precipitation_probability,rain,snowfall,"
                "wind_speed_10m,wind_gusts_10m",
                "temperature_unit": "fahrenheit",
                "wind_speed_unit": "mph",
                "precipitation_unit": "inch",
                "timezone": "GMT",
                "start_hour": min(times).strftime(hour),
                "end_hour": (max(times) + timedelta(hours=GAME_HOURS)).strftime(hour),
            },
        )
    response.raise_for_status()
    answer = response.json()
    forecasts = answer if isinstance(answer, list) else [answer]  # one place isn't in a list
    return {
        game_id: _summary(forecast["hourly"], kickoff)
        for (game_id, (_, kickoff)), forecast in zip(kickoffs.items(), forecasts, strict=True)
    }
