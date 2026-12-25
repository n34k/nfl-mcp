"""Score nflverse player-weeks with each Sleeper league's own rules."""

import psycopg
from psycopg import sql


def _between(column: str, low: int, high: int | None = None) -> str:
    upper = f" and {column} < {high}" if high else ""
    return f"({column} >= {low}{upper})::int"


# Sleeper scoring key -> how to count it from player_week_stats.
RULES = {
    "pass_yd": "passing_yards",
    "pass_td": "passing_tds",
    "pass_int": "passing_interceptions",
    "pass_2pt": "passing_2pt_conversions",
    "pass_att": "attempts",
    "pass_cmp": "completions",
    "pass_sack": "sacks_suffered",
    "pass_fd": "passing_first_downs",
    "rush_yd": "rushing_yards",
    "rush_td": "rushing_tds",
    "rush_2pt": "rushing_2pt_conversions",
    "rush_att": "carries",
    "rush_fd": "rushing_first_downs",
    "rec": "receptions",
    "rec_yd": "receiving_yards",
    "rec_td": "receiving_tds",
    "rec_2pt": "receiving_2pt_conversions",
    "rec_fd": "receiving_first_downs",
    "bonus_rec_te": "case when position = 'TE' then receptions end",
    "bonus_rec_rb": "case when position = 'RB' then receptions end",
    "bonus_rec_wr": "case when position = 'WR' then receptions end",
    "bonus_pass_yd_300": _between("passing_yards", 300, 400),
    "bonus_pass_yd_400": _between("passing_yards", 400),
    "bonus_rush_yd_100": _between("rushing_yards", 100, 200),
    "bonus_rush_yd_200": _between("rushing_yards", 200),
    "bonus_rec_yd_100": _between("receiving_yards", 100, 200),
    "bonus_rec_yd_200": _between("receiving_yards", 200),
    "bonus_rush_rec_yd_100": _between("(rushing_yards + receiving_yards)", 100, 200),
    "bonus_rush_rec_yd_200": _between("(rushing_yards + receiving_yards)", 200),
    "fum": "fumbles_total",
    "fum_lost": "fumbles_lost_total",
    "fum_rec_td": "fumble_recovery_tds",
    "st_td": "special_teams_tds",
    "fgm": "fg_made",
    "fgm_yds": "fg_made_distance",
    "fgm_0_19": "fg_made_0_19",
    "fgm_20_29": "fg_made_20_29",
    "fgm_30_39": "fg_made_30_39",
    "fgm_40_49": "fg_made_40_49",
    "fgm_50_59": "fg_made_50_59",
    "fgm_60p": "fg_made_60_",
    "fgm_50p": "coalesce(fg_made_50_59, 0) + coalesce(fg_made_60_, 0)",
    "fgmiss": "coalesce(fg_missed, 0) + coalesce(fg_blocked, 0)",
    "xpm": "pat_made",
    "xpmiss": "coalesce(pat_missed, 0) + coalesce(pat_blocked, 0)",
}
# Rules for team defenses, which are not scored here.
DEFENSE_KEYS = {
    "blk_kick", "def_td", "def_2pt", "ff", "fum_rec", "int", "sack", "safe", "st_ff", "st_fum_rec",
}  # fmt: skip
DEFENSE_PREFIXES = ("def_", "pts_allow", "yds_allow")
SCORED_POSITIONS = ["QB", "RB", "FB", "WR", "TE", "K"]


def unsupported_rules(scoring: dict) -> list[str]:
    """Active rules we would silently leave out of a player's score."""
    return sorted(
        key
        for key, value in scoring.items()
        if value
        and key not in RULES
        and key not in DEFENSE_KEYS
        and not key.startswith(DEFENSE_PREFIXES)
    )


def score_league(conn: psycopg.Connection, league_id: str, scoring: dict) -> int:
    active = {key: value for key, value in scoring.items() if value and key in RULES}
    total = sql.SQL(" + ").join(
        [sql.SQL("0")]
        + [
            sql.SQL("{} * coalesce({}, 0)").format(sql.Literal(value), sql.SQL(RULES[key]))
            for key, value in active.items()
        ]
    )
    with conn.transaction():
        conn.execute("delete from league_player_points where league_id = %s", (league_id,))
        return conn.execute(
            sql.SQL(
                "insert into league_player_points (league_id, season, week, gsis_id, points) "
                "select {}, season, week, player_id, round(({})::numeric, 2) "
                "from player_week_stats where position = any({}) "
                # Two-way players can be listed on defense, so include anyone Sleeper lists.
                "or player_id in (select gsis_id from player_map)"
            ).format(sql.Literal(league_id), total, sql.Literal(SCORED_POSITIONS))
        ).rowcount
