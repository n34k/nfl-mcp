"""Everything the MCP tools read. Each public function backs one tool and returns plain dicts.

Raises LookupFailed, with a message Claude can act on, when an input matches nothing or
too much.
"""

import logging
import os
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import httpx
import psycopg
from psycopg.rows import dict_row, tuple_row

from .names import TEAM_CODES, normalize
from .sleeper import Sleeper, roster_row
from .weather import STADIUMS, bad_weather

log = logging.getLogger("nfl_mcp.queries")

EASTERN = ZoneInfo("America/New_York")
POSITIONS = ("QB", "RB", "WR", "TE", "K")
BENCH_SLOTS = {"BN", "IR", "TAXI"}
FLEX_SLOTS = {
    "FLEX": ("RB", "WR", "TE"),
    "WRRB_FLEX": ("RB", "WR"),
    "REC_FLEX": ("WR", "TE"),
    "SUPER_FLEX": ("QB", "RB", "WR", "TE"),
}
EMPTY_SLOT = "0"  # Sleeper's player ID for a lineup slot nobody fills
LAST_FANTASY_WEEK = 17
RECENT_WEEKS = 3
SQL_MAX_ROWS = 200
SQL_MAX_CHARACTERS = 50_000


class LookupFailed(Exception):
    """The input didn't lead to exactly one thing. The message says what to try instead."""


def connect() -> psycopg.Connection:
    """Open a connection as nfl_reader, which can only read. Rows come back as dicts."""
    return psycopg.connect(
        os.environ["MCP_DATABASE_URL"],
        row_factory=dict_row,
        connect_timeout=10,
        prepare_threshold=None,  # the pooled Neon URL can't be relied on to keep them
    )


def sleeper() -> Sleeper:
    return Sleeper(timeout=8)


def now() -> datetime:
    return datetime.now(UTC)


# --- Shared lookups ---------------------------------------------------------------------


def _league(conn, season: int | None) -> dict:
    """The user's league for a season, or the newest one."""
    leagues = conn.execute(
        "select l.* from leagues l where exists (select 1 from league_users u "
        "where u.league_id = l.league_id and u.is_me) order by season desc, name"
    ).fetchall()
    if not leagues:
        raise LookupFailed("No leagues are loaded. Run `nfl-mcp backfill` first.")
    wanted = season or leagues[0]["season"]
    found = [x for x in leagues if x["season"] == wanted]
    if not found:
        have = ", ".join(str(s) for s in sorted({x["season"] for x in leagues}))
        raise LookupFailed(f"No league for {wanted}. Seasons available: {have}.")
    if len(found) > 1:
        names = ", ".join(x["name"] for x in found)
        raise LookupFailed(f"{wanted} has several leagues ({names}); only one is supported.")
    # nflverse has the newest season's stats; older leagues are finished.
    return {**found[0], "is_current": wanted == leagues[0]["season"]}


def _week(conn, league: dict) -> int:
    """The week being played, or the last fantasy week for a finished season."""
    if not league["is_current"]:
        return LAST_FANTASY_WEEK
    try:
        state = sleeper().get("state/nfl")
        if int(state["season"]) != league["season"] or state["season_type"] == "post":
            return LAST_FANTASY_WEEK
        return max(1, state["week"]) if state["season_type"] == "regular" else 1
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        log.warning("Sleeper is unreachable; working out the week from the schedule")
    row = conn.execute(
        "select min(week) as week from games "
        "where season = %s and game_type = 'REG' and home_score is null",
        (league["season"],),
    ).fetchone()
    return row["week"] or LAST_FANTASY_WEEK


def _stored_source(conn, season: int) -> dict:
    row = conn.execute(
        "select max(finished_at) as at from load_runs "
        "where dataset = 'leagues' and season = %s and status = 'ok'",
        (season,),
    ).fetchone()
    return {"source": "database", "updated_at": row["at"].isoformat() if row["at"] else None}


def _live_or_stored(conn, league: dict, live: bool, path: str, convert, stored) -> tuple:
    """Return (data, source), from Sleeper when `live` and reachable, else from `stored()`."""
    if live:
        try:
            if data := sleeper().get(path):
                source = {"source": "sleeper_live", "updated_at": now().isoformat()}
                return [convert(x) for x in data], source
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            log.warning("Sleeper failed (%s); using stored data", type(error).__name__)
    return stored(), _stored_source(conn, league["season"])


def _rosters(conn, league: dict) -> tuple[dict[int, dict], dict]:
    def stored():
        return conn.execute(
            "select * from league_rosters where league_id = %s", (league["league_id"],)
        ).fetchall()

    path = f"league/{league['league_id']}/rosters"
    rows, source = _live_or_stored(conn, league, league["is_current"], path, roster_row, stored)
    return {r["roster_id"]: r for r in rows}, source


def _teams(conn, league: dict, rosters: dict[int, dict]) -> dict[int, dict]:
    """roster_id -> team name, manager name and whether it's the user's."""
    users = {
        u["user_id"]: u
        for u in conn.execute(
            "select * from league_users where league_id = %s", (league["league_id"],)
        ).fetchall()
    }
    teams = {}
    for roster_id, r in rosters.items():
        user = users.get(r["owner_id"], {})
        manager = user.get("display_name")
        teams[roster_id] = {
            "team": user.get("team_name") or manager or f"Team {roster_id}",
            "manager": manager,
            "is_me": bool(user.get("is_me")),
        }
    return teams


def _pick_team(teams: dict[int, dict], wanted: str | None) -> int:
    if wanted is None:
        mine = [i for i, t in teams.items() if t["is_me"]]
        if not mine:
            raise LookupFailed("The user has no team in this league. Pass a team name.")
        return mine[0]
    text = wanted.strip().casefold()
    names = {i: [(t[k] or "").casefold() for k in ("team", "manager")] for i, t in teams.items()}
    found = [i for i, n in names.items() if text in n]
    if not found and text:
        found = [i for i, n in names.items() if any(text in x for x in n)]
    if len(found) != 1:
        choices = ", ".join(f"{teams[i]['team']} ({teams[i]['manager']})" for i in found or teams)
        problem = "Several teams match" if found else "No team matches"
        raise LookupFailed(f"{problem} {wanted!r}. Choose one of: {choices}.")
    return found[0]


def _find_player(conn, wanted: str) -> dict:
    """Find one player by name or Sleeper player ID."""
    text = wanted.strip()
    query = (
        "select p.player_id, full_name as name, position, team, search_rank, m.gsis_id "
        "from sleeper_players p left join player_map m on m.sleeper_id = p.player_id"
    )
    if text.isdigit():
        row = conn.execute(f"{query} where p.player_id = %s", (text,)).fetchone()
        if not row:
            raise LookupFailed(f"No player has ID {text}. Try the player's name.")
        return row
    key = normalize(text)
    players = conn.execute(query).fetchall() if key else []
    found = [p for p in players if normalize(p["name"]) == key]
    found = found or [p for p in players if key in normalize(p["name"])]
    # Someone on an NFL team is a likelier target than a retired player with the same name.
    found = [p for p in found if p["team"]] or found
    if len(found) == 1:
        return found[0]
    if not found:
        raise LookupFailed(f"No player matches {wanted!r}. Check the spelling or use a last name.")
    found.sort(key=lambda p: p["search_rank"] or 10**9)
    choices = "; ".join(
        f"{p['name']} ({p['position']}, {p['team'] or 'no team'}, player_id {p['player_id']})"
        for p in found[:8]
    )
    raise LookupFailed(
        f"{len(found)} players match {wanted!r}: {choices}. Call again with a player_id."
    )


def _defense_ranks(conn, league: dict, week: int) -> dict[tuple, dict]:
    """(NFL team, position) -> fantasy points per game allowed before `week`, and its rank."""
    rows = conn.execute(
        """
        with allowed as (
            select s.opponent_team as team,
                   case when s.position = 'FB' then 'RB' else s.position end as position,
                   sum(p.points) / count(distinct s.week) as points
            from player_week_stats s
            join league_player_points p
              on p.gsis_id = s.player_id and p.season = s.season and p.week = s.week
            where p.league_id = %s and s.season = %s and s.week < %s
              and s.position in ('QB', 'RB', 'FB', 'WR', 'TE', 'K')
            group by 1, 2
        )
        select team, position, round(points, 1)::float8 as points_allowed_per_game,
               rank() over (partition by position order by points desc)::int as rank
        from allowed
        """,
        (league["league_id"], league["season"], week),
    ).fetchall()
    return {(r.pop("team"), r.pop("position")): r for r in rows}


def _weather(outdoor: dict[str, tuple[str, datetime]]) -> dict[str, dict]:
    """Game ID -> what to add to an outdoor game: nothing unless the weather is bad or unknown.

    outdoor: game ID -> (stadium_id, kickoff).
    """
    known = {game_id: g for game_id, g in outdoor.items() if g[0] in STADIUMS}
    try:
        forecasts = bad_weather(known)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        log.warning("Forecast failed (%s)", type(error).__name__)
        forecasts = {}
    extra = {}
    for game_id in outdoor:
        if game_id not in forecasts:
            extra[game_id] = {"weather_unavailable": True}
        elif forecasts[game_id]:
            extra[game_id] = {"weather": forecasts[game_id]}
    return extra


def _games(conn, season: int, week: int, teams: set[str]) -> dict[str, dict]:
    """NFL team -> its game that week, seen from that team's side.

    Weather is checked for `teams` only, in outdoor games that haven't started.
    """
    games, outdoor, sides = {}, {}, defaultdict(list)
    for g in conn.execute(
        "select * from games where season = %s and week = %s", (season, week)
    ).fetchall():
        kickoff = None
        if g["gameday"] and g["gametime"]:
            kickoff = datetime.fromisoformat(f"{g['gameday']}T{g['gametime']}").replace(
                tzinfo=EASTERN
            )
        playing = {g["home_team"], g["away_team"]} & teams
        if playing and g["roof"] == "outdoors" and kickoff and kickoff > now():
            # Overseas games can carry the home team's stadium_id, so don't trust it there.
            stadium = None if g["location"] == "Neutral" else g["stadium_id"]
            outdoor[g["game_id"]] = (stadium, kickoff)
        for side, other, sign in (("home", "away", 1), ("away", "home", -1)):
            # nflverse's spread_line is the points the home team is favored by.
            favored_by = None if g["spread_line"] is None else sign * g["spread_line"]
            total = g["total_line"]
            games[g[f"{side}_team"]] = {
                "opponent": g[f"{other}_team"],
                "home": side == "home",
                "kickoff": kickoff.isoformat() if kickoff else None,
                "started": bool(kickoff and kickoff <= now()),
                "favored_by": favored_by,
                "implied_team_points": (
                    None
                    if favored_by is None or total is None
                    else round((total + favored_by) / 2, 1)
                ),
            }
            sides[g["game_id"]].append(games[g[f"{side}_team"]])
    for game_id, extra in _weather(outdoor).items():
        for game in sides[game_id]:
            game.update(extra)
    return games


def _player_facts(conn, league: dict, ids: list[str], week: int) -> dict[str, dict]:
    """player_id -> form before `week` and, in the current season, injury and that week's game.

    Averages are per game in which the player recorded a stat.
    """
    rows = conn.execute(
        """
        with wanted as (
            select p.*, m.gsis_id as nfl_id from sleeper_players p
            left join player_map m on m.sleeper_id = p.player_id
            where p.player_id = any(%(ids)s)
        ), form as (
            select gsis_id, count(*)::int as games,
                   round(avg(points), 1)::float8 as season_average,
                   (count(*) filter (where week >= %(since)s))::int as recent_games,
                   round(avg(points) filter (where week >= %(since)s), 1)::float8
                       as recent_average
            from league_player_points
            where league_id = %(league)s and season = %(season)s and week < %(week)s
              and gsis_id in (select nfl_id from wanted)
            group by gsis_id
        ), usage as (
            select player_id as gsis_id,
                   round(avg(coalesce(targets, 0)), 1)::float8 as targets,
                   round(avg(coalesce(carries, 0)), 1)::float8 as carries
            from player_week_stats
            where season = %(season)s and week >= %(since)s and week < %(week)s
              and player_id in (select nfl_id from wanted)
            group by player_id
        ), snaps as (
            select n.gsis_id, round(avg(s.offense_pct)::numeric * 100)::int as snap_pct
            from snap_counts s join players n on n.pfr_id = s.pfr_player_id
            where s.season = %(season)s and s.week >= %(since)s and s.week < %(week)s
              and n.gsis_id in (select nfl_id from wanted)
            group by n.gsis_id
        )
        select w.player_id, w.full_name, w.position, w.team, w.injury_status,
               w.injury_body_part, f.games, f.season_average, f.recent_games,
               f.recent_average, u.targets, u.carries, s.snap_pct
        from wanted w
        left join form f on f.gsis_id = w.nfl_id
        left join usage u on u.gsis_id = w.nfl_id
        left join snaps s on s.gsis_id = w.nfl_id
        """,
        {
            "ids": ids,
            "league": league["league_id"],
            "season": league["season"],
            "week": week,
            "since": max(1, week - RECENT_WEEKS),
        },
    ).fetchall()
    current = league["is_current"]
    nfl_teams = {TEAM_CODES.get(r["team"], r["team"]) for r in rows}
    games = _games(conn, league["season"], week, nfl_teams) if current else {}
    ranks = _defense_ranks(conn, league, week) if current else {}
    facts = {}
    for r in rows:
        fact = {
            "player_id": r["player_id"],
            "name": r["full_name"],
            "position": r["position"],
            "nfl_team": r["team"],
            "season_average": r["season_average"],
            "games": r["games"] or 0,
            "last_3_weeks": {
                "average": r["recent_average"],
                "games": r["recent_games"] or 0,
                "targets_per_game": r["targets"],
                "carries_per_game": r["carries"],
                "snap_pct": r["snap_pct"],
            },
        }
        if current:
            game = games.get(TEAM_CODES.get(r["team"], r["team"]))
            if game:
                position = "RB" if r["position"] == "FB" else r["position"]
                game = {**game, "opponent_vs_position": ranks.get((game["opponent"], position))}
            fact["injury"] = (
                {"status": r["injury_status"], "body_part": r["injury_body_part"]}
                if r["injury_status"]
                else None
            )
            fact["game"] = game  # None means a bye week, or no NFL team
        facts[r["player_id"]] = fact
    return facts


def _facts_for(facts: dict[str, dict], player_id: str) -> dict:
    return facts.get(player_id) or {"player_id": player_id, "name": f"Unknown ({player_id})"}


def _starting_slots(league: dict) -> list[str]:
    return [s for s in league["roster_positions"] if s not in BENCH_SLOTS]


def _heading(league: dict, week: int | None = None) -> dict:
    heading = {"league": league["name"], "season": league["season"]}
    return heading if week is None else {**heading, "week": week}


# --- One function per tool --------------------------------------------------------------


def league_overview(season: int | None = None) -> dict:
    """League settings and standings."""
    with connect() as conn:
        league = _league(conn, season)
        rosters, source = _rosters(conn, league)
        teams = _teams(conn, league, rosters)
        ordered = sorted(
            rosters.values(),
            key=lambda r: (r["wins"] + r["ties"] / 2, r["points_for"]),
            reverse=True,
        )
        budget = league["settings"].get("waiver_budget")
        return {
            **_heading(league, _week(conn, league)),
            "status": league["status"],
            "playoffs_start_week": league["settings"].get("playoff_week_start"),
            "starting_slots": _starting_slots(league),
            "scoring": {k: v for k, v in sorted(league["scoring_settings"].items()) if v},
            "standings": [
                {
                    "rank": rank,
                    **teams[r["roster_id"]],
                    "wins": r["wins"],
                    "losses": r["losses"],
                    "ties": r["ties"],
                    "points_for": float(r["points_for"]),
                    "points_against": float(r["points_against"]),
                    "waiver_budget_left": (
                        None if budget is None else budget - (r["waiver_budget_used"] or 0)
                    ),
                }
                for rank, r in enumerate(ordered, 1)
            ],
            "data": source,
        }


def roster(team: str | None = None, season: int | None = None) -> dict:
    """One fantasy team's starters, bench and injured reserve, with facts on each player.

    team: part of a team or manager name; the user's own team by default.
    """
    with connect() as conn:
        league = _league(conn, season)
        week = _week(conn, league)
        rosters, source = _rosters(conn, league)
        teams = _teams(conn, league, rosters)
        roster_id = _pick_team(teams, team)
        mine = rosters[roster_id]
        facts = _player_facts(conn, league, mine["players"], week)
        reserve = set(mine["reserve"] or [])
        starters = mine["starters"] or []
        return {
            **_heading(league, week),
            **teams[roster_id],
            "starters": [
                {"slot": slot, "player": None if p == EMPTY_SLOT else _facts_for(facts, p)}
                for slot, p in zip(_starting_slots(league), starters, strict=False)
            ],
            "bench": [
                _facts_for(facts, p)
                for p in mine["players"]
                if p not in reserve and p not in starters
            ],
            "injured_reserve": [_facts_for(facts, p) for p in mine["players"] if p in reserve],
            "data": source,
        }


STAT_COLUMNS = (
    "completions attempts passing_yards passing_tds passing_interceptions carries "
    "rushing_yards rushing_tds targets receptions receiving_yards receiving_tds "
    "fumbles_lost_total fg_made fg_att pat_made pat_att"
).split()


def player_stats(player: str, season: int | None = None, last_weeks: int | None = None) -> dict:
    """A player's weekly stats, with points under the newest league's scoring rules.

    player: a name or Sleeper player ID. season: any NFL season since 2022.
    last_weeks: only the most recent N games.
    """
    with connect() as conn:
        league = _league(conn, None)
        season = season or league["season"]
        found = _find_player(conn, player)
        # Column names come from this module, never from the caller.
        stats = ", ".join(f"s.{c}" for c in STAT_COLUMNS)
        games = conn.execute(
            f"""
            select s.week, s.season_type, s.team, s.opponent_team as opponent,
                   p.points::float8 as fantasy_points,
                   round(c.offense_pct::numeric * 100)::int as snap_pct, {stats}
            from player_week_stats s
            left join league_player_points p
              on p.gsis_id = s.player_id and p.season = s.season and p.week = s.week
             and p.league_id = %s
            left join players n on n.gsis_id = s.player_id
            left join snap_counts c on c.pfr_player_id = n.pfr_id and c.game_id = s.game_id
            where s.player_id = %s and s.season = %s
            order by s.week desc limit %s
            """,
            (league["league_id"], found["gsis_id"], season, last_weeks),
        ).fetchall()
        if not games:
            seasons = conn.execute(
                "select distinct season from player_week_stats where player_id = %s order by 1",
                (found["gsis_id"],),
            ).fetchall()
            have = ", ".join(str(r["season"]) for r in seasons) or "none"
            raise LookupFailed(
                f"{found['name']} has no stats for {season}. Seasons with stats: {have}."
            )
        scores = [g["fantasy_points"] for g in games if g["fantasy_points"] is not None]
        return {
            "player_id": found["player_id"],
            "name": found["name"],
            "position": found["position"],
            "nfl_team": found["team"],
            "season": season,
            "scored_with_rules_of": f"{league['name']} {league['season']}",
            "games": len(games),
            "average_points": round(sum(scores) / len(scores), 1) if scores else None,
            "total_points": round(sum(scores), 2),
            # Leave out stats that don't apply, such as field goals for a receiver.
            "weeks": [
                {k: v for k, v in g.items() if v or k in ("fantasy_points", "snap_pct")}
                for g in games
            ],
        }


def _live_matchup(m: dict) -> dict:
    scored = m.get("players_points") or {}
    starters = [p for p in m.get("starters") or [] if p != EMPTY_SLOT]
    custom = m.get("custom_points")
    return {
        "roster_id": m["roster_id"],
        "matchup_id": m.get("matchup_id"),
        "points": m.get("points") if custom is None else custom,
        "players": [(p, scored.get(p), p in starters) for p in m.get("players") or []],
    }


def matchup(team: str | None = None, week: int | None = None, season: int | None = None) -> dict:
    """A team's head-to-head matchup in one week, with both lineups.

    `opponent` is None when the team doesn't play, such as a playoff bye.
    """
    with connect() as conn:
        league = _league(conn, season)
        this_week = _week(conn, league)
        week = week or this_week
        if not 1 <= week <= 18:
            raise LookupFailed(f"Week {week} doesn't exist. Use 1 to 18.")
        upcoming = league["is_current"] and week >= this_week

        def stored():
            players = defaultdict(list)
            for p in conn.execute(
                "select * from matchup_players where league_id = %s and week = %s",
                (league["league_id"], week),
            ).fetchall():
                if p["player_id"] != EMPTY_SLOT:
                    points = None if p["points"] is None else float(p["points"])
                    players[p["roster_id"]].append((p["player_id"], points, p["is_starter"]))
            return [
                {**m, "players": players[m["roster_id"]]}
                for m in conn.execute(
                    "select roster_id, matchup_id, points::float8 as points from matchups "
                    "where league_id = %s and week = %s",
                    (league["league_id"], week),
                ).fetchall()
            ]

        path = f"league/{league['league_id']}/matchups/{week}"
        entries, source = _live_or_stored(conn, league, upcoming, path, _live_matchup, stored)
        rosters, _ = _rosters(conn, league)
        teams = _teams(conn, league, rosters)
        roster_id = _pick_team(teams, team)
        by_roster = {e["roster_id"]: e for e in entries}
        mine = by_roster.get(roster_id)
        if not mine:
            raise LookupFailed(f"Sleeper has no week {week} matchups for {league['season']}.")
        other = None
        if mine["matchup_id"] is not None:
            other = next(
                (
                    e
                    for e in entries
                    if e["matchup_id"] == mine["matchup_id"] and e["roster_id"] != roster_id
                ),
                None,
            )
        ids = [p for e in (mine, other) if e for p, _, _ in e["players"]]
        facts = _player_facts(conn, league, ids, week)

        def side(entry: dict) -> dict:
            starters, bench = [], []
            for player_id, points, is_starter in entry["players"]:
                fact = _facts_for(facts, player_id)
                if not upcoming:
                    # Injury status is today's, so it would mislead about a past week.
                    fact = {k: fact.get(k) for k in ("player_id", "name", "position")}
                (starters if is_starter else bench).append({**fact, "points": points})
            return {
                **teams[entry["roster_id"]],
                "points": entry["points"],
                "empty_starting_slots": len(_starting_slots(league)) - len(starters),
                "starters": starters,
                "bench": bench,
            }

        return {
            **_heading(league, week),
            "is_final": not upcoming,
            "team": side(mine),
            "opponent": side(other) if other else None,
            "data": source,
        }


def free_agents(position: str | None = None, limit: int = 10) -> dict:
    """Unrostered players, by points scored over the last three weeks.

    position: QB, RB, WR, TE or K; all of them by default.
    """
    if position is not None and position not in POSITIONS:
        raise LookupFailed(f"Unknown position {position!r}. Use one of {', '.join(POSITIONS)}.")
    with connect() as conn:
        league = _league(conn, None)
        week = _week(conn, league)
        rosters, source = _rosters(conn, league)
        taken = [p for r in rosters.values() for p in r["players"] or []]
        rows = conn.execute(
            """
            select p.player_id, coalesce(sum(s.points), 0)::float8 as recent_total
            from sleeper_players p
            join player_map m on m.sleeper_id = p.player_id
            left join league_player_points s
              on s.gsis_id = m.gsis_id and s.league_id = %s and s.season = %s
             and s.week >= %s and s.week < %s
            where p.active and p.team is not null and p.player_id <> all(%s)
              and p.fantasy_positions && %s::text[]
            group by p.player_id, p.search_rank
            order by recent_total desc, p.search_rank nulls last
            limit %s
            """,
            (
                league["league_id"],
                league["season"],
                week - RECENT_WEEKS,
                week,
                taken,
                [position] if position else list(POSITIONS),
                limit,
            ),
        ).fetchall()
        facts = _player_facts(conn, league, [r["player_id"] for r in rows], week)
        return {
            **_heading(league, week),
            "players": [
                {**facts[r["player_id"]], "last_3_weeks_total": round(r["recent_total"], 1)}
                for r in rows
            ],
            "data": source,
        }


def compare(players: list[str]) -> dict:
    """The same facts for several players, plus their recent scores and who rosters them.

    players: names or Sleeper player IDs.
    """
    with connect() as conn:
        league = _league(conn, None)
        week = _week(conn, league)
        found = {}
        for wanted in players:
            player = _find_player(conn, wanted)
            found[player["player_id"]] = player
        if len(found) < 2:
            raise LookupFailed("Give at least two different players to compare.")
        rosters, source = _rosters(conn, league)
        teams = _teams(conn, league, rosters)
        owner = {p: teams[i]["team"] for i, r in rosters.items() for p in r["players"] or []}
        scores = defaultdict(list)
        for r in conn.execute(
            "select gsis_id, week, points::float8 as points from league_player_points "
            "where league_id = %s and season = %s and week < %s and gsis_id = any(%s) "
            "order by week desc",
            (
                league["league_id"],
                league["season"],
                week,
                [p["gsis_id"] for p in found.values()],
            ),
        ).fetchall():
            scores[r["gsis_id"]].append({"week": r["week"], "points": r["points"]})
        facts = _player_facts(conn, league, list(found), week)
        return {
            **_heading(league, week),
            "players": [
                {
                    **facts[player_id],
                    "rostered_by": owner.get(player_id),
                    "recent_scores": scores[p["gsis_id"]][:5],
                }
                for player_id, p in found.items()
            ],
            "data": source,
        }


def replacement_levels(
    points: list[tuple[str, float]], slots: list[str], teams: int
) -> dict[str, float]:
    """Position -> points of the best player left once every team fills its starting slots.

    points: (position, season points) for every player.
    """
    left = defaultdict(list)
    for position, value in sorted(points, key=lambda x: x[1], reverse=True):
        left[position].append(value)
    for slot in slots:
        if slot in left:
            left[slot] = left[slot][teams:]
    for slot in slots:
        for _ in range(teams if slot in FLEX_SLOTS else 0):
            options = [p for p in FLEX_SLOTS[slot] if left[p]]
            if options:
                left[max(options, key=lambda p: left[p][0])].pop(0)
    return {position: values[0] if values else 0.0 for position, values in left.items()}


def score_picks(picks: list[dict], window: int) -> None:
    """Add `expected` and `over_expected` to each graded pick, from the picks made after it.

    Only later picks count, because those players were still available. With no graded pick in
    the next `window`, expected is 0: a replacement-level player.
    Each pick has pick_no, graded and value. Ungraded picks get None and set no expectations.
    """
    graded = [p for p in picks if p["graded"]]
    for pick in picks:
        if not pick["graded"]:
            pick["expected"] = pick["over_expected"] = None
            continue
        later = [p["value"] for p in graded if 0 < p["pick_no"] - pick["pick_no"] <= window]
        pick["expected"] = round(sum(later) / len(later), 1) if later else 0.0
        pick["over_expected"] = round(pick["value"] - pick["expected"], 1)


def draft_grades(season: int | None = None, team: str | None = None) -> dict:
    """How each team's draft picks turned out, best draft first.

    value: season points above a replacement starter at the position, never below zero.
    over_expected: value minus the average value of the next full round of picks.
    A team's score is the sum of over_expected. Keepers and team defenses aren't graded.
    team: list all of one team's picks. Otherwise each team shows only its best and worst.
    """
    with connect() as conn:
        league = _league(conn, season)
        rosters, _ = _rosters(conn, league)
        teams = _teams(conn, league, rosters)
        totals = conn.execute(
            """
            select p.gsis_id, sp.position, sum(p.points)::float8 as points
            from league_player_points p
            join player_map m on m.gsis_id = p.gsis_id
            join sleeper_players sp on sp.player_id = m.sleeper_id
            where p.league_id = %s and p.season = %s and p.week <= %s
            group by 1, 2
            """,
            (league["league_id"], league["season"], LAST_FANTASY_WEEK),
        ).fetchall()
        through = conn.execute(
            "select max(week) as week from league_player_points "
            "where league_id = %s and season = %s and week <= %s",
            (league["league_id"], league["season"], LAST_FANTASY_WEEK),
        ).fetchone()["week"]
        rows = conn.execute(
            """
            select d.pick_no, d.round, d.roster_id, d.is_keeper, d.player_id,
                   sp.full_name as name, sp.position, m.gsis_id
            from draft_picks d join drafts using (draft_id)
            left join sleeper_players sp on sp.player_id = d.player_id
            left join player_map m on m.sleeper_id = d.player_id
            where drafts.league_id = %s order by d.pick_no
            """,
            (league["league_id"],),
        ).fetchall()
        if not rows or not through:
            raise LookupFailed(f"The {league['season']} draft can't be graded yet.")
        slots = _starting_slots(league)
        levels = replacement_levels(
            [(t["position"], t["points"]) for t in totals], slots, league["total_rosters"]
        )
        points = {t["gsis_id"]: t["points"] for t in totals}
        picks = []
        for r in rows:
            total = points.get(r["gsis_id"], 0.0)
            picks.append(
                {
                    "pick_no": r["pick_no"],
                    "round": r["round"],
                    "roster_id": r["roster_id"],
                    "name": r["name"] or f"Unknown ({r['player_id']})",
                    "position": r["position"],
                    "is_keeper": r["is_keeper"],
                    "graded": not r["is_keeper"] and r["position"] in POSITIONS,
                    "season_points": round(total, 1),
                    "value": round(max(0.0, total - levels.get(r["position"], 0.0)), 1),
                }
            )
        score_picks(picks, window=league["total_rosters"])
        by_team = defaultdict(list)
        for pick in picks:
            by_team[pick.pop("roster_id")].append(pick)
        graded = []
        for roster_id, own in by_team.items():
            scored = [p for p in own if p["over_expected"] is not None]
            detail = {"picks": own}
            if team is None:
                best = sorted(scored, key=lambda p: p["over_expected"], reverse=True)
                detail = {
                    "best_pick": best[0] if best else None,
                    "worst_pick": best[-1] if best else None,
                }
            score = round(sum(p["over_expected"] for p in scored), 1)
            graded.append({"roster_id": roster_id, **teams[roster_id], "score": score, **detail})
        graded.sort(key=lambda t: t["score"], reverse=True)
        graded = [{"rank": i, **t} for i, t in enumerate(graded, 1)]
        if team is not None:
            wanted = _pick_team(teams, team)
            graded = [t for t in graded if t["roster_id"] == wanted]
        for t in graded:
            del t["roster_id"]
        return {
            **_heading(league),
            "points_through_week": through,
            "replacement_points": {p: round(levels.get(p, 0.0), 1) for p in POSITIONS},
            "teams": graded,
        }


def run_sql(sql: str) -> dict:
    """Run one SELECT written by Claude.

    The nfl_reader role is what makes this safe: it has no permission to write. The rest
    protects against slow queries and oversized results.
    """
    # As a subquery, only a SELECT is valid and the limit always applies. The newline keeps a
    # trailing "--" comment from hiding the closing bracket.
    query = f"select * from (\n{sql.strip().rstrip(';')}\n) as result limit {SQL_MAX_ROWS + 1}"
    with connect() as conn:
        conn.execute("set transaction read only")
        conn.execute("set local statement_timeout = '5s'")
        try:
            # Pipeline mode makes Postgres refuse more than one statement per call.
            with conn.pipeline(), conn.cursor(row_factory=tuple_row) as cur:
                cur.execute(query)
                rows = cur.fetchall()
                columns = [c.name for c in cur.description]
        except psycopg.errors.QueryCanceled as error:
            raise LookupFailed(
                "The query took over 5 seconds. Filter by season or player, or aggregate less."
            ) from error
        except psycopg.Error as error:
            if not error.sqlstate:
                raise  # a connection problem, not a mistake in the SQL
            raise LookupFailed(
                f"Postgres rejected the query: {error.diag.message_primary}. "
                "Send one SELECT statement."
            ) from error
        # Undo any setting the query changed, so it can't leak into the shared connection.
        conn.rollback()
    values = [[float(v) if isinstance(v, Decimal) else v for v in row] for row in rows]
    if len(str(values)) > SQL_MAX_CHARACTERS:
        raise LookupFailed("The result is too large. Select fewer columns or rows, or aggregate.")
    return {
        "columns": columns,
        "rows": values[:SQL_MAX_ROWS],
        "truncated": len(values) > SQL_MAX_ROWS,
    }
