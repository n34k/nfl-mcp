"""Query tests on made-up data in temporary tables, which hide the real ones."""

import os
from contextlib import contextmanager
from datetime import UTC, datetime

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from nfl_mcp import queries
from nfl_mcp.sleeper import Sleeper

needs_db = pytest.mark.skipif(
    "LOADER_DATABASE_URL" not in os.environ, reason="needs a database (.env)"
)
TABLES = (
    "leagues league_users league_rosters matchups matchup_players drafts draft_picks load_runs "
    "sleeper_players player_map players player_week_stats league_player_points snap_counts games"
).split()
# player_id: (name, position, NFL team, points in weeks 1 and 2)
PLAYERS = {
    "1": ("Quinn Example", "QB", "LAR", (20, 30)),
    "2": ("Rex Sample", "RB", "NYG", (10, 12)),
    "3": ("Alex Same", "WR", "NYG", (5, 5)),
    "4": ("Alex Same", "WR", "LAR", (8, 4)),
    "5": ("Free Agentson", "RB", "NYG", (1, 25)),
    "6": ("Kit Kicker", "K", "LAR", (7, 7)),
}


def insert(conn, table, rows):
    names = ", ".join(rows[0])
    values = ", ".join(f"%({c})s" for c in rows[0])
    with conn.cursor() as cur:
        cur.executemany(f"insert into {table} ({names}) values ({values})", rows)


def roster(roster_id, owner, players, starters, wins):
    return {
        "roster_id": roster_id,
        "owner_id": owner,
        "players": players,
        "starters": starters,
        "reserve": [],
        "settings": {"wins": wins, "losses": 2 - wins, "ties": 0, "fpts": 50, "fpts_decimal": 25},
    }


def fill(conn):
    conn.execute(
        "; ".join(f"create temp table {t} (like public.{t} including all)" for t in TABLES)
    )
    for season, league_id in ((2025, "old"), (2026, "new")):
        insert(
            conn,
            "leagues",
            [
                {
                    "league_id": league_id,
                    "season": season,
                    "name": "Test League",
                    "total_rosters": 2,
                    "roster_positions": ["QB", "RB", "BN"],
                    "settings": Jsonb({"waiver_budget": 100, "playoff_week_start": 15}),
                    "scoring_settings": Jsonb({"rec": 1.0, "pass_td": 4.0, "fum": 0}),
                }
            ],
        )
        insert(
            conn,
            "league_users",
            [
                {"league_id": league_id, "user_id": u, "display_name": d, "team_name": t,
                 "is_me": u == "me"}
                for u, d, t in (("me", "tester", "Mock Turtles"), ("you", "rival", None))
            ],
        )  # fmt: skip
    insert(
        conn,
        "league_rosters",
        [
            {"league_id": lid, "roster_id": i, "owner_id": owner, "players": players,
             "starters": players, "wins": 1, "losses": 1, "ties": 0, "points_for": 40 + i,
             "points_against": 40}
            for lid in ("old", "new") for i, owner, players in ((1, "me", ["1"]), (2, "you", ["2"]))
        ],
    )  # fmt: skip
    insert(
        conn,
        "sleeper_players",
        [
            {"player_id": i, "full_name": n, "position": p, "fantasy_positions": [p], "team": t,
             "active": True, "search_rank": int(i)}
            for i, (n, p, t, _) in PLAYERS.items()
        ],
    )  # fmt: skip
    insert(
        conn,
        "player_map",
        [{"sleeper_id": i, "gsis_id": f"g{i}", "method": "test"} for i in PLAYERS],
    )
    insert(conn, "players", [{"gsis_id": f"g{i}", "pfr_id": f"p{i}"} for i in PLAYERS])
    weeks = [
        (i, week, points, position, "LA" if team == "LAR" else team)
        for i, (_, position, team, scores) in PLAYERS.items()
        for week, points in enumerate(scores, 1)
    ]
    insert(
        conn,
        "player_week_stats",
        [
            {"player_id": f"g{i}", "season": 2026, "week": w, "position": pos, "team": team,
             "opponent_team": "DAL", "season_type": "REG", "game_id": f"{w}{team}", "targets": 4,
             "receptions": 0}
            for i, w, _, pos, team in weeks
        ],
    )  # fmt: skip
    insert(
        conn,
        "league_player_points",
        [
            {"league_id": "new", "season": 2026, "week": w, "gsis_id": f"g{i}", "points": points}
            for i, w, points, _, _ in weeks
        ],
    )
    insert(
        conn,
        "snap_counts",
        [{"game_id": "1LA", "pfr_player_id": "p1", "season": 2026, "week": 1, "offense_pct": 0.9}],
    )
    insert(
        conn,
        "games",
        [
            {"game_id": "a", "season": 2026, "week": 3, "game_type": "REG", "home_team": "LA",
             "away_team": "DAL", "gameday": "2026-09-27", "gametime": "13:00",
             "spread_line": -4.0, "total_line": 44.0, "roof": "outdoors", "location": "Home",
             "stadium_id": "CHI98"}
        ],
    )  # fmt: skip
    insert(
        conn,
        "matchups",
        [
            {"league_id": "new", "week": 1, "roster_id": i, "matchup_id": m, "points": p}
            for i, m, p in ((1, 1, 20), (2, 1, 10))
        ],
    )
    insert(
        conn,
        "matchup_players",
        [
            {"league_id": "new", "week": 1, "roster_id": i, "player_id": p, "points": x,
             "is_starter": True}
            for i, p, x in ((1, "1", 20), (2, "2", 10))
        ],
    )  # fmt: skip
    insert(conn, "drafts", [{"draft_id": "d", "league_id": "new"}])
    insert(
        conn,
        "draft_picks",
        [
            {"draft_id": "d", "pick_no": n, "round": 1, "roster_id": r, "player_id": p,
             "is_keeper": k}
            for n, r, p, k in ((1, 1, "1", False), (2, 2, "2", False), (3, 1, "5", True))
        ],
    )  # fmt: skip


@pytest.fixture(scope="module")
def database():
    with psycopg.connect(
        os.environ["LOADER_DATABASE_URL"], autocommit=True, row_factory=dict_row
    ) as conn:
        fill(conn)
        yield conn


@pytest.fixture
def live(database, monkeypatch):
    """Point the queries at the test data. The returned dict is what Sleeper will answer."""

    @contextmanager
    def connect():
        yield database

    answers = {
        "state/nfl": {"season": "2026", "season_type": "regular", "week": 3},
        "league/new/rosters": [
            roster(1, "me", ["1", "4"], ["1", "0"], wins=2),
            roster(2, "you", ["2"], ["2"], wins=0),
        ],
        "league/new/matchups/3": [
            {"roster_id": 1, "matchup_id": 1, "points": 9.5, "players": ["1", "4"],
             "starters": ["1", "0"], "players_points": {"1": 9.5}},
            {"roster_id": 2, "matchup_id": None, "points": 0, "players": ["2"], "starters": ["2"]},
        ],
    }  # fmt: skip

    def answer(request):
        path = request.url.path.removeprefix("/v1/")
        return httpx.Response(200, json=answers[path]) if path in answers else httpx.Response(500)

    monkeypatch.setattr(queries, "connect", connect)
    monkeypatch.setattr(queries, "sleeper", lambda: Sleeper(httpx.MockTransport(answer)))
    monkeypatch.setattr(queries, "now", lambda: datetime(2026, 9, 27, 16, tzinfo=UTC))
    monkeypatch.setattr(queries, "bad_weather", dict.fromkeys)  # good weather everywhere
    return answers


@needs_db
def test_overview_uses_live_standings(live):
    result = queries.league_overview()
    assert (result["season"], result["week"]) == (2026, 3)
    assert result["data"]["source"] == "sleeper_live"
    assert [(t["team"], t["wins"], t["is_me"]) for t in result["standings"]] == [
        ("Mock Turtles", 2, True),
        ("rival", 0, False),
    ]
    assert result["standings"][0]["points_for"] == 50.25
    assert result["scoring"] == {"pass_td": 4.0, "rec": 1.0}


@needs_db
def test_stored_data_is_used_when_sleeper_is_down(live):
    live.clear()
    result = queries.league_overview()
    assert result["data"]["source"] == "database"
    assert result["week"] == 3  # from the schedule
    assert result["standings"][0]["wins"] == 1


@needs_db
def test_past_season_is_never_live(live):
    result = queries.league_overview(2025)
    assert (result["data"]["source"], result["week"]) == ("database", 17)


@needs_db
def test_roster_shows_empty_slots_and_game_from_the_teams_side(live):
    result = queries.roster()
    quarterback, empty = result["starters"]
    assert empty == {"slot": "RB", "player": None}
    assert [p["player_id"] for p in result["bench"]] == ["4"]
    player = quarterback["player"]
    assert (player["season_average"], player["last_3_weeks"]["snap_pct"]) == (25.0, 90)
    game = player["game"]
    # LAR in Sleeper is LA in nflverse, and a negative line makes the home team the underdog.
    assert (game["opponent"], game["favored_by"], game["implied_team_points"]) == ("DAL", -4, 20)
    assert game["started"] is False  # 13:00 in New York is 17:00 UTC
    assert game["opponent_vs_position"] == {"points_allowed_per_game": 25.0, "rank": 1}


def quarterbacks_game():
    return queries.roster()["starters"][0]["player"]["game"]


@needs_db
def test_weather_shows_only_when_bad_or_unknown(live, monkeypatch):
    assert not {"weather", "weather_unavailable"} & set(quarterbacks_game())

    wind = {"concerns": ["wind"]}
    monkeypatch.setattr(queries, "bad_weather", lambda games: dict.fromkeys(games, wind))
    assert quarterbacks_game()["weather"] == wind

    def fail(games):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(queries, "bad_weather", fail)
    assert quarterbacks_game()["weather_unavailable"] is True


@needs_db
@pytest.mark.parametrize(
    "change",
    ["roof = 'dome'", "roof = null", "gametime = '11:00'"],
    ids=["dome", "null", "started"],
)
def test_no_forecast_for_indoor_or_started_games(live, database, monkeypatch, change):
    asked = []
    monkeypatch.setattr(queries, "bad_weather", lambda games: asked.extend(games) or {})
    with database.transaction(force_rollback=True):
        database.execute(f"update games set {change}")
        game = quarterbacks_game()
    assert asked == []
    assert not {"weather", "weather_unavailable"} & set(game)


@needs_db
def test_team_is_found_by_part_of_a_name(live):
    assert queries.roster("RIV")["team"] == "rival"
    with pytest.raises(queries.LookupFailed, match="Mock Turtles"):
        queries.roster("nobody")


@needs_db
def test_ambiguous_player_lists_ids_that_work(live):
    with pytest.raises(queries.LookupFailed, match="player_id 3.*player_id 4"):
        queries.player_stats("alex same")
    assert queries.player_stats("4")["nfl_team"] == "LAR"


@needs_db
def test_player_stats(live):
    result = queries.player_stats("quinn", last_weeks=1)
    assert (result["games"], result["total_points"]) == (1, 30)
    assert "fg_made" not in result["weeks"][0]
    with pytest.raises(queries.LookupFailed, match="Seasons with stats: 2026"):
        queries.player_stats("quinn", 2023)


@needs_db
def test_matchup_live_and_past(live):
    now = queries.matchup()
    assert now["opponent"] is None  # no matchup shares its ID
    assert (now["team"]["points"], now["team"]["empty_starting_slots"]) == (9.5, 1)
    past = queries.matchup(week=1)
    assert past["is_final"] and past["data"]["source"] == "database"
    assert past["opponent"]["starters"][0] == {
        "player_id": "2", "name": "Rex Sample", "position": "RB", "points": 10,
    }  # fmt: skip


@needs_db
def test_free_agents_leave_out_live_rosters(live):
    names = [p["name"] for p in queries.free_agents()["players"]]
    assert names == ["Free Agentson", "Kit Kicker", "Alex Same"]  # by recent points
    assert [p["position"] for p in queries.free_agents("K")["players"]] == ["K"]


@needs_db
def test_compare(live):
    first, second = queries.compare(["Rex Sample", "5"])["players"]
    assert (first["rostered_by"], second["rostered_by"]) == ("rival", None)
    assert second["recent_scores"][0] == {"week": 2, "points": 25}
    with pytest.raises(queries.LookupFailed, match="two different"):
        queries.compare(["5", "Free Agentson"])


@needs_db
def test_draft_grades(live):
    result = queries.draft_grades()
    # Nobody is left over at QB or RB, so replacement is 0 and the picks are worth 50 and 22.
    # The first is measured against the second, which has no graded pick after it.
    assert [(t["rank"], t["team"], t["score"]) for t in result["teams"]] == [
        (1, "Mock Turtles", 28),
        (2, "rival", 22),
    ]
    assert result["teams"][0]["best_pick"]["name"] == "Quinn Example"


@needs_db
def test_draft_grades_for_one_team_skip_keepers(live):
    (mine,) = queries.draft_grades(team="turtles")["teams"]
    assert [(p["name"], p["graded"], p["over_expected"]) for p in mine["picks"]] == [
        ("Quinn Example", True, 28),
        ("Free Agentson", False, None),
    ]


def test_replacement_is_the_best_player_left_after_starters_and_flex():
    points = [("RB", p) for p in (100, 90, 80, 10)] + [("WR", p) for p in (95, 70, 60)]
    # Two teams start 1 RB and 1 WR each, then fill FLEX with the 80 and the 60.
    levels = queries.replacement_levels(points, ["RB", "WR", "FLEX"], 2)
    assert (levels["RB"], levels["WR"]) == (10, 0)


def test_expected_value_comes_from_later_graded_picks():
    picks = [
        {"pick_no": n, "graded": g, "value": v}
        for n, g, v in ((1, True, 50.0), (2, False, 999.0), (3, True, 10.0), (20, True, 5.0))
    ]
    queries.score_picks(picks, window=12)
    assert [p["over_expected"] for p in picks] == [40.0, None, 10.0, 5.0]


needs_reader = pytest.mark.skipif(
    "MCP_DATABASE_URL" not in os.environ, reason="needs a database (.env)"
)


@needs_reader
def test_sql_returns_rows_and_says_when_it_cut_them():
    result = queries.run_sql("select n, 1.5 as x from generate_series(1, 500) n -- note")
    assert result["columns"] == ["n", "x"]
    assert (len(result["rows"]), result["rows"][0], result["truncated"]) == (200, [1, 1.5], True)
    result = queries.run_sql("select '50%' as p;")
    assert result == {"columns": ["p"], "rows": [["50%"]], "truncated": False}


@needs_reader
@pytest.mark.parametrize(
    "sql",
    [
        "insert into load_runs (dataset) values ('x')",
        "with x as (delete from load_runs returning 1) select * from x",
        "select 1; select 2",
        "select 1) as a; set statement_timeout = 0; select * from (select 2",
        "set statement_timeout = 0",
        "select nope",
        "select repeat('x', 60000)",
    ],
)
def test_sql_refuses(sql):
    with pytest.raises(queries.LookupFailed):
        queries.run_sql(sql)


@needs_reader
def test_sql_times_out_even_if_the_query_changes_the_limit():
    with pytest.raises(queries.LookupFailed, match="5 seconds"):
        queries.run_sql("select set_config('statement_timeout', '0', false), pg_sleep(8)")
