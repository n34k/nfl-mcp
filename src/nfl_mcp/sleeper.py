"""Small client for Sleeper's public, read-only API (https://docs.sleeper.com)."""

from concurrent.futures import ThreadPoolExecutor

import httpx

BASE_URL = "https://api.sleeper.app/v1/"


class Sleeper:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(
            base_url=BASE_URL,
            timeout=30,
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
