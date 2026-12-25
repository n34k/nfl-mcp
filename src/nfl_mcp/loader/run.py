"""Run a full load and record how each part went."""

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import psycopg

from ..sleeper import Sleeper
from . import nflverse
from .matching import build_player_map
from .scoring import score_league, unsupported_rules
from .sleeper_sync import sync_league, sync_players

log = logging.getLogger("nfl_mcp.loader")


def run(database_url: str, username: str, backfill: bool = False) -> dict:
    """Refresh the current season, or every season since 2022 when `backfill` is set.

    One failing part doesn't stop the others: it is logged and its old data stays.
    """
    run_id = uuid.uuid4()
    results = {"ok": 0, "skipped": 0, "failed": 0}
    api = Sleeper()
    with (
        psycopg.connect(database_url, autocommit=True, connect_timeout=20) as conn,
        httpx.Client(
            follow_redirects=True, timeout=60, transport=httpx.HTTPTransport(retries=2)
        ) as http,
    ):

        def step(name: str, season: int | None, action: Callable) -> None:
            started, rows, updated, message = datetime.now(UTC), None, None, None
            try:
                result = action()
                rows, updated = result if isinstance(result, tuple) else (result, None)
                status = "ok"
            except nflverse.NotPublished as error:
                status, message = "skipped", f"not published yet: {error}"
            except Exception as error:
                log.exception("%s %s failed", name, season or "")
                status, message = "failed", f"{type(error).__name__}: {error}"[:500]
            results[status] += 1
            log.info("%s %s: %s %s", name, season or "", status, message or f"{rows} rows")
            conn.execute(
                "insert into load_runs (run_id, dataset, season, status, row_count, "
                "source_updated_at, message, started_at) values (%s,%s,%s,%s,%s,%s,%s,%s)",
                (run_id, name, season, status, rows, updated, message, started),
            )

        current = api.current_season()
        seasons = range(nflverse.FIRST_SEASON, current + 1) if backfill else [current]

        for dataset in (nflverse.PLAYERS, nflverse.GAMES):
            step(dataset.table, None, lambda d=dataset: nflverse.load(conn, http, d, current))
        for season in seasons:
            for dataset in nflverse.SEASONAL:
                step(
                    dataset.table,
                    season,
                    lambda d=dataset, s=season: nflverse.load(conn, http, d, s),
                )
        step(
            "depth_charts",
            current,
            lambda: nflverse.load(conn, http, nflverse.DEPTH_CHARTS, current),
        )
        step("sleeper_players", None, lambda: sync_players(conn, api))
        step("player_map", None, lambda: build_player_map(conn, http))

        def sync_leagues(season: int) -> int:
            user_id = api.user_id(username)
            rows = 0
            for league in api.leagues(user_id, season):
                # A league renewed on Sleeper but never drafted has nothing to load.
                drafts = api.get(f"league/{league['league_id']}/drafts")
                if season < current and all(d["status"] == "pre_draft" for d in drafts):
                    continue
                rows += sync_league(conn, api, league, user_id)
            return rows

        for season in seasons:
            step("leagues", season, lambda s=season: sync_leagues(s))

        def score_all() -> int:
            rows = 0
            for league_id, scoring in conn.execute(
                "select league_id, scoring_settings from leagues"
            ).fetchall():
                if missing := unsupported_rules(scoring):
                    log.warning("scoring rules not supported: %s", ", ".join(missing))
                rows += score_league(conn, league_id, scoring)
            return rows

        step("league_player_points", None, score_all)
    return results
