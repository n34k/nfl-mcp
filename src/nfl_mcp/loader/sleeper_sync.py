"""Copy Sleeper players and fantasy leagues into Postgres."""

from datetime import UTC, datetime

import psycopg
from psycopg.types.json import Jsonb

from ..sleeper import Sleeper
from .db import SuspiciousLoad

WEEKS = range(1, 19)
FANTASY_POSITIONS = {"QB", "RB", "WR", "TE", "K", "FB", "DEF"}


def _insert(conn: psycopg.Connection, table: str, rows: list[dict]) -> None:
    """Insert dicts that share the same keys. Table and keys come from this module only."""
    if not rows:
        return
    columns = list(rows[0])
    names = ", ".join(columns)
    values = ", ".join(f"%({c})s" for c in columns)
    with conn.cursor() as cur:
        cur.executemany(f"insert into {table} ({names}) values ({values})", rows)


def _time(ms: int | None) -> datetime | None:
    return datetime.fromtimestamp(ms / 1000, UTC) if ms else None


def _points(settings: dict, key: str) -> float:
    return (settings.get(key) or 0) + (settings.get(f"{key}_decimal") or 0) / 100


def _json(value) -> Jsonb | None:
    return Jsonb(value) if value else None


def sync_players(conn: psycopg.Connection, api: Sleeper) -> int:
    fields = (
        "full_name position fantasy_positions team status active injury_status "
        "injury_body_part injury_notes practice_participation depth_chart_position "
        "depth_chart_order age years_exp search_rank"
    ).split()
    rows = []
    for player_id, p in api.get("players/nfl").items():
        if not FANTASY_POSITIONS & {p.get("position"), *(p.get("fantasy_positions") or [])}:
            continue
        row = {"player_id": player_id, **{f: p.get(f) for f in fields}}
        row["full_name"] = (
            p.get("full_name") or f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()
        )
        row["gsis_id"] = (p.get("gsis_id") or "").strip() or None
        rows.append(row)
    with conn.transaction():
        old = conn.execute("select count(*) from sleeper_players").fetchone()[0]
        if len(rows) < old * 0.9:
            raise SuspiciousLoad(f"sleeper_players: got {len(rows)} rows, had {old}")
        conn.execute("delete from sleeper_players")
        _insert(conn, "sleeper_players", rows)
    return len(rows)


def sync_league(conn: psycopg.Connection, api: Sleeper, league: dict, my_user_id: str) -> int:
    """Replace everything stored for one league season."""
    lid = league["league_id"]
    users, rosters, drafts = api.get_many(
        [f"league/{lid}/{part}" for part in ("users", "rosters", "drafts")]
    )
    matchups = api.get_many([f"league/{lid}/matchups/{w}" for w in WEEKS])
    transactions = api.get_many([f"league/{lid}/transactions/{w}" for w in WEEKS])
    picks = api.get_many([f"draft/{d['draft_id']}/picks" for d in drafts])
    if not rosters or not users:
        raise SuspiciousLoad(f"league {league['season']}: no rosters or users returned")

    def arr(value):
        return list(value) if value else []

    matchup_rows, player_rows = [], []
    for week, entries in zip(WEEKS, matchups, strict=True):
        for m in entries or []:
            key = {"league_id": lid, "week": week, "roster_id": m["roster_id"]}
            points = m["custom_points"] if m.get("custom_points") is not None else m.get("points")
            matchup_rows.append({**key, "matchup_id": m.get("matchup_id"), "points": points})
            starters = set(m.get("starters") or [])
            scored = m.get("players_points") or {}
            for pid in dict.fromkeys(m.get("players") or []):
                player_rows.append(
                    {
                        **key,
                        "player_id": pid,
                        "points": scored.get(pid),
                        "is_starter": pid in starters,
                    }
                )

    with conn.transaction():
        conn.execute("delete from leagues where league_id = %s", (lid,))
        _insert(
            conn,
            "leagues",
            [
                {
                    "league_id": lid,
                    "season": int(league["season"]),
                    "name": league["name"].strip(),
                    "status": league.get("status"),
                    "previous_league_id": league.get("previous_league_id"),
                    "total_rosters": league.get("total_rosters"),
                    "roster_positions": arr(league.get("roster_positions")),
                    "settings": Jsonb(league["settings"]),
                    "scoring_settings": Jsonb(league["scoring_settings"]),
                }
            ],
        )
        _insert(
            conn,
            "league_users",
            [
                {
                    "league_id": lid,
                    "user_id": u["user_id"],
                    "display_name": u.get("display_name"),
                    "team_name": (u.get("metadata") or {}).get("team_name"),
                    "is_me": u["user_id"] == my_user_id,
                }
                for u in users
            ],
        )
        _insert(
            conn,
            "league_rosters",
            [
                {
                    "league_id": lid,
                    "roster_id": r["roster_id"],
                    "owner_id": r.get("owner_id"),
                    **{k: arr(r.get(k)) for k in ("players", "starters", "reserve", "keepers")},
                    **{k: r["settings"].get(k) or 0 for k in ("wins", "losses", "ties")},
                    "points_for": _points(r["settings"], "fpts"),
                    "points_against": _points(r["settings"], "fpts_against"),
                    "max_points_for": _points(r["settings"], "ppts"),
                    "waiver_position": r["settings"].get("waiver_position"),
                    "waiver_budget_used": r["settings"].get("waiver_budget_used"),
                }
                for r in rosters
            ],
        )
        _insert(conn, "matchups", matchup_rows)
        _insert(conn, "matchup_players", player_rows)
        _insert(
            conn,
            "transactions",
            [
                {
                    "league_id": lid,
                    "transaction_id": t["transaction_id"],
                    "week": week,
                    "type": t.get("type"),
                    "status": t.get("status"),
                    "created_at": _time(t.get("created")),
                    "roster_ids": arr(t.get("roster_ids")),
                    **{k: _json(t.get(k)) for k in ("adds", "drops", "draft_picks", "settings")},
                }
                for week, entries in zip(WEEKS, transactions, strict=True)
                for t in entries or []
            ],
        )
        _insert(
            conn,
            "drafts",
            [
                {
                    "draft_id": d["draft_id"],
                    "league_id": lid,
                    "type": d.get("type"),
                    "status": d.get("status"),
                    "rounds": d["settings"].get("rounds"),
                    "started_at": _time(d.get("start_time")),
                }
                for d in drafts
            ],
        )
        _insert(
            conn,
            "draft_picks",
            [
                {
                    "draft_id": d["draft_id"],
                    **{
                        k: p.get(k)
                        for k in (
                            "pick_no",
                            "round",
                            "draft_slot",
                            "roster_id",
                            "picked_by",
                            "player_id",
                        )
                    },
                    "is_keeper": bool(p.get("is_keeper")),
                }
                for d, draft in zip(drafts, picks, strict=True)
                for p in draft or []
            ],
        )
    return len(player_rows)
