"""Load nflverse data files into Postgres."""

import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime

import httpx
import polars as pl
import psycopg

from .db import replace_slice

RELEASES = "https://github.com/nflverse/nflverse-data/releases/download"
PLAYER_IDS = "https://raw.githubusercontent.com/dynastyprocess/data/master/files/db_playerids.csv"
FIRST_SEASON = 2022


class NotPublished(Exception):
    """The source has no file for this season yet."""


def _latest_snapshot(frame: pl.DataFrame) -> pl.DataFrame:
    return frame.filter(pl.col("dt") == pl.col("dt").max())


@dataclass(frozen=True)
class Dataset:
    table: str
    path: str
    seasonal: bool = True
    prepare: Callable[[pl.DataFrame], pl.DataFrame] = lambda frame: frame


SEASONAL = [
    Dataset("player_week_stats", "stats_player/stats_player_week_{season}.parquet"),
    Dataset("team_week_stats", "stats_team/stats_team_week_{season}.parquet"),
    Dataset("snap_counts", "snap_counts/snap_counts_{season}.parquet"),
    Dataset("injuries", "injuries/injuries_{season}.parquet"),
    Dataset("weekly_rosters", "weekly_rosters/roster_weekly_{season}.parquet"),
]
GAMES = Dataset(
    "games",
    "schedules/games.parquet",
    seasonal=False,
    prepare=lambda f: f.filter(pl.col("season") >= FIRST_SEASON),
)
PLAYERS = Dataset(
    "players",
    "players/players.parquet",
    seasonal=False,
    prepare=lambda f: f.filter(pl.col("gsis_id").is_not_null()),
)
# The file holds a full snapshot per day; only the newest is useful for lineup questions.
DEPTH_CHARTS = Dataset(
    "depth_charts",
    "depth_charts/depth_charts_{season}.parquet",
    seasonal=False,
    prepare=_latest_snapshot,
)


def download(http: httpx.Client, url: str) -> tuple[bytes, datetime | None]:
    response = http.get(url)
    if response.status_code == 404:
        raise NotPublished(url.rsplit("/", 1)[-1])
    response.raise_for_status()
    modified = response.headers.get("last-modified")
    return response.content, parsedate_to_datetime(modified) if modified else None


def load(
    conn: psycopg.Connection, http: httpx.Client, dataset: Dataset, season: int
) -> tuple[int, datetime | None]:
    content, updated = download(http, f"{RELEASES}/{dataset.path.format(season=season)}")
    frame = dataset.prepare(pl.read_parquet(io.BytesIO(content)))
    where = {"season": season} if dataset.seasonal else None
    return replace_slice(conn, dataset.table, frame, where), updated
