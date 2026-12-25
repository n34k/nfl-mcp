"""Match Sleeper player IDs to nflverse player IDs."""

import io
import re
import unicodedata

import httpx
import polars as pl
import psycopg

from .db import replace_slice
from .nflverse import PLAYER_IDS, download

# Sleeper and nflverse disagree on a few team codes.
TEAM_CODES = {"LAR": "LA", "JAC": "JAX", "WSH": "WAS", "OAK": "LV"}


SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def name_parts(name: str | None) -> list[str]:
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    words = re.sub(r"[^a-z ]", "", plain.lower().replace("-", " ")).split()
    return words[:1] + [w for w in words[1:] if w not in SUFFIXES]


def normalize(name: str | None) -> str:
    return "".join(name_parts(name))


def same_person(a: str | None, b: str | None) -> bool:
    """Whether two names could be one player: they share a word, or match when joined up."""
    return bool(set(name_parts(a)) & set(name_parts(b))) or normalize(a) == normalize(b)


def match_players(
    sleeper: list[tuple], nfl: list[tuple], by_source: dict[str, dict[str, str]]
) -> dict[str, tuple[str, str]]:
    """Return {sleeper_id: (gsis_id, method)}, trying the most reliable source first.

    sleeper: (sleeper_id, name, position, team). nfl: (gsis_id, name, position, team).
    The ID lists contain a few errors, so an ID counts only if the names are compatible.
    A name match counts only when exactly one player on that team fits.
    """
    nfl_names = {row[0]: row[1] for row in nfl}
    by_name: dict[tuple, set[str]] = {}
    for gsis_id, name, position, team in nfl:
        if team:
            by_name.setdefault((normalize(name), team, position), set()).add(gsis_id)
            by_name.setdefault((normalize(name), team), set()).add(gsis_id)
    result = {}
    for sleeper_id, name, position, team in sleeper:
        for method, ids in by_source.items():
            gsis_id = ids.get(sleeper_id)
            if gsis_id in nfl_names and same_person(name, nfl_names[gsis_id]):
                result[sleeper_id] = (gsis_id, method)
                break
        else:
            key = (normalize(name), TEAM_CODES.get(team, team))
            for found in (by_name.get((*key, position), set()), by_name.get(key, set())):
                if len(found) == 1:
                    result[sleeper_id] = (next(iter(found)), "name")
                    break
    return result


def build_player_map(conn: psycopg.Connection, http: httpx.Client) -> int:
    content, _ = download(http, PLAYER_IDS)
    ids = pl.read_csv(io.BytesIO(content), infer_schema=False, null_values=["NA", ""])
    ids = ids.drop_nulls(["sleeper_id", "gsis_id"])
    by_source = {
        "nflverse_roster": dict(
            conn.execute(
                "select distinct on (sleeper_id) sleeper_id, gsis_id from weekly_rosters "
                "where sleeper_id is not null and gsis_id is not null "
                "order by sleeper_id, season desc, week desc"
            ).fetchall()
        ),
        "dynastyprocess": dict(ids.select("sleeper_id", "gsis_id").iter_rows()),
        "sleeper": dict(
            conn.execute(
                "select player_id, gsis_id from sleeper_players where gsis_id is not null"
            ).fetchall()
        ),
    }
    matched = match_players(
        conn.execute(
            "select player_id, full_name, position, team from sleeper_players "
            "where position <> 'DEF'"
        ).fetchall(),
        conn.execute("select gsis_id, display_name, position, latest_team from players").fetchall(),
        by_source,
    )
    frame = pl.DataFrame(
        [(s, g, m) for s, (g, m) in matched.items()],
        schema=["sleeper_id", "gsis_id", "method"],
        orient="row",
    )
    return replace_slice(conn, "player_map", frame)
