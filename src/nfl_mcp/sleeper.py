"""Small client for Sleeper's public, read-only API (https://docs.sleeper.com)."""

from concurrent.futures import ThreadPoolExecutor

import httpx

BASE_URL = "https://api.sleeper.app/v1/"


def _points(settings: dict, key: str) -> float:
    return (settings.get(key) or 0) + (settings.get(f"{key}_decimal") or 0) / 100


def roster_row(r: dict) -> dict:
    """A roster from the API, in the shape of the league_rosters table (without league_id)."""
    return {
        "roster_id": r["roster_id"],
        "owner_id": r.get("owner_id"),
        **{k: list(r.get(k) or []) for k in ("players", "starters", "reserve", "keepers")},
        **{k: r["settings"].get(k) or 0 for k in ("wins", "losses", "ties")},
        "points_for": _points(r["settings"], "fpts"),
        "points_against": _points(r["settings"], "fpts_against"),
        "max_points_for": _points(r["settings"], "ppts"),
        "waiver_position": r["settings"].get("waiver_position"),
        "waiver_budget_used": r["settings"].get("waiver_budget_used"),
    }


class Sleeper:
    def __init__(self, transport: httpx.BaseTransport | None = None, timeout: float = 30):
        self._http = httpx.Client(
            base_url=BASE_URL,
            timeout=timeout,
            transport=transport or httpx.HTTPTransport(retries=2),
        )

    def get(self, path: str):
        response = self._http.get(path)
        response.raise_for_status()
        return response.json()

    def get_many(self, paths: list[str]) -> list:
        """Fetch several paths at once, keeping their order."""
        with ThreadPoolExecutor(6) as pool:
            return list(pool.map(self.get, paths))

    def current_season(self) -> int:
        return int(self.get("state/nfl")["season"])

    def user_id(self, username: str) -> str:
        user = self.get(f"user/{username}")
        if not user:
            raise ValueError("Sleeper username not found")
        return user["user_id"]

    def leagues(self, user_id: str, season: int) -> list[dict]:
        return self.get(f"user/{user_id}/leagues/nfl/{season}") or []
