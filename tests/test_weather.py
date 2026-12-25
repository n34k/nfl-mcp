from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from nfl_mcp.weather import bad_weather

KICKOFF = datetime(2026, 12, 27, 13, 0, tzinfo=ZoneInfo("America/New_York"))  # 18:00 UTC
CALM = {
    "temperature_2m": 20, "precipitation_probability": 10, "rain": 0, "snowfall": 0,
    "wind_speed_10m": 5, "wind_gusts_10m": 10,
}  # fmt: skip


def forecast(**changes):
    """Hourly values from 17:00 to 22:00 UTC. A change is one value, or one for each hour."""
    hourly = {"time": [f"2026-12-27T{h}:00" for h in range(17, 23)]}
    for name, value in {**CALM, **changes}.items():
        hourly[name] = value if isinstance(value, list) else [value] * 6
    return {"hourly": hourly}


def check(answer, games=1, status=200):
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=answer))
    kickoffs = {f"g{i}": ("CHI98", KICKOFF) for i in range(games)}
    return bad_weather(kickoffs, transport)


@pytest.mark.parametrize(
    ("changes", "concerns"),
    [
        ({"wind_speed_10m": 15}, ["wind"]),
        ({"wind_gusts_10m": 30}, ["wind"]),
        ({"rain": 0.1}, ["rain"]),
        ({"snowfall": 0.2, "wind_speed_10m": 20}, ["wind", "snow"]),
    ],
)
def test_bad_weather_is_reported(changes, concerns):
    assert check(forecast(**changes))["g0"]["concerns"] == concerns


def test_cold_calm_weather_is_not_reported():
    assert check(forecast()) == {"g0": None}


def test_only_the_hours_of_the_game_count():
    assert check(forecast(wind_speed_10m=[40, 5, 5, 5, 5, 40])) == {"g0": None}


def test_each_game_gets_its_own_forecast():
    result = check([forecast(), forecast(rain=0.3)], games=2)
    assert result["g0"] is None
    assert result["g1"]["rain_inches"] == 1.2


def test_missing_hours_are_an_error_not_good_weather():
    with pytest.raises(ValueError):
        check(forecast(wind_speed_10m=[5, 5, None, 5, 5, 5]))
    with pytest.raises(httpx.HTTPError):
        check({}, status=500)


def test_no_outdoor_games_means_no_request():
    assert bad_weather({}, httpx.MockTransport(lambda request: 1 / 0)) == {}
