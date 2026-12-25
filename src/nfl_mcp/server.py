"""The MCP server: the tools Claude can call.

Claude never sees this code. For each tool it sees only the name, the description, the
inputs and the output shape, so those have to say when to use the tool and what comes back.
"""

from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import queries

mcp = MCPServer(
    "nfl",
    # Sent once when Claude connects: advice that applies to every tool.
    instructions=(
        "NFL stats and the user's Sleeper fantasy league. Points always use the league's own "
        "scoring rules. There are no projections: base advice on recent form, matchup, "
        "injuries and betting lines, and say so. An NFL game has `weather` only when bad weather "
        "is forecast at an outdoor stadium: then weigh it, as wind hurts passing and kicking "
        "most. `weather_unavailable` means it couldn't be checked, so say that. With neither, "
        "leave weather out of the answer."
    ),
)

# Hints for the client. Claude Code can use them when deciding whether to ask permission.
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

# Annotated adds a description to an input. "| None = None" makes the input optional.
Season = Annotated[
    int | None, Field(description="League season, such as 2025. Default: the newest one.")
]
Team = Annotated[
    str | None,
    Field(description="Part of a team or manager name. Default: the user's own team."),
]


# 1. The output shape. The SDK turns these classes into a schema that Claude sees, and
#    checks every result against it.


class DataSource(BaseModel):
    source: Literal["sleeper_live", "database"]
    updated_at: str | None = Field(description="When this data was fetched (ISO 8601)")


class Standing(BaseModel):
    rank: int
    team: str
    manager: str | None
    is_me: bool = Field(description="True for the user's own team")
    wins: int
    losses: int
    ties: int
    points_for: float
    points_against: float
    waiver_budget_left: int | None


class LeagueOverview(BaseModel):
    league: str
    season: int
    week: int = Field(description="Week being played, or 17 for a finished season")
    status: str | None
    playoffs_start_week: int | None
    starting_slots: list[str]
    scoring: dict[str, float] = Field(description="Points per stat, using Sleeper's stat keys")
    standings: list[Standing] = Field(description="Ordered by wins, then points scored")
    data: DataSource


# 2. The tool. The decorator registers it, the function name becomes the tool name, the type
#    hints become the input schema, and the docstring becomes the description.
@mcp.tool(title="League overview", annotations=READ_ONLY)
def get_league_overview(season: Season = None) -> LeagueOverview:
    """Get the user's fantasy league settings and regular-season standings.

    Use this for questions about standings, records, playoffs, scoring rules or lineup slots,
    and to find the names of the other teams. It doesn't list players.
    """
    # 3. Errors. Claude reads a ToolError's message and can fix its call. Any other exception
    #    reaches Claude only as "Error executing tool", which gives it nothing to work with.
    try:
        return LeagueOverview(**queries.league_overview(season))
    except queries.LookupFailed as error:
        raise ToolError(str(error)) from error


@mcp.tool(title="Roster", annotations=READ_ONLY)
def get_roster(team: Team = None, season: Season = None) -> dict[str, Any]:
    """Get one fantasy team's current starters, bench and injured reserve.

    Each player comes with injury status, season and last-3-week averages, recent usage, and
    this week's NFL game: opponent, betting line, and how many points that opponent allows to
    the position (rank 1 allows the most, so it is the best matchup). A null player is an empty
    lineup slot; a null game is a bye. Players whose game has started can't be moved. A game
    has `weather` only if bad weather is forecast.

    Use this for "who should I start?", "who's on my bench?" or to see another team's players.
    For a past season it returns the final roster, without injuries or games.
    """
    try:
        return queries.roster(team, season)
    except queries.LookupFailed as error:
        raise ToolError(str(error)) from error


@mcp.tool(title="Player stats", annotations=READ_ONLY)
def get_player_stats(
    player: Annotated[str, Field(min_length=2, description="Player name or Sleeper player_id")],
    season: Annotated[
        int | None, Field(ge=2022, description="NFL season, 2022 or later. Default: this one.")
    ] = None,
    last_weeks: Annotated[
        int | None, Field(ge=1, le=22, description="Only the player's most recent N games")
    ] = None,
) -> dict[str, Any]:
    """Get one NFL player's game-by-game stats and fantasy points, newest game first.

    Works for any player, rostered or not. Stats that were zero are left out. Points for every
    season use the newest league's scoring rules. To weigh players against each other, use
    compare_players instead.
    """
    try:
        return queries.player_stats(player, season, last_weeks)
    except queries.LookupFailed as error:
        raise ToolError(str(error)) from error


class MatchupSide(BaseModel):
    team: str
    manager: str | None
    is_me: bool
    points: float | None = Field(description="Points so far, or the final score")
    empty_starting_slots: int
    starters: list[dict[str, Any]]
    bench: list[dict[str, Any]]


class Matchup(BaseModel):
    league: str
    season: int
    week: int
    is_final: bool = Field(description="False for the current week, even once games have started")
    team: MatchupSide
    opponent: MatchupSide | None = Field(description="Null for a bye or an unscheduled week")
    data: DataSource


@mcp.tool(title="Weekly matchup", annotations=READ_ONLY)
def get_matchup(
    team: Team = None,
    week: Annotated[int | None, Field(ge=1, le=18, description="Default: this week")] = None,
    season: Season = None,
) -> Matchup:
    """Get a fantasy team's head-to-head matchup for one week: both lineups and scores.

    Use this for "am I winning?", "who do I play?" or past results. In the current week each
    player also has recent form, injury and NFL game details; `game.started` shows who has
    already kicked off, and `game.weather` appears only if bad weather is forecast. Points of 0
    before kickoff mean "not played yet".
    """
    try:
        return Matchup(**queries.matchup(team, week, season))
    except queries.LookupFailed as error:
        raise ToolError(str(error)) from error


@mcp.tool(title="Free agents", annotations=READ_ONLY)
def find_free_agents(
    position: Annotated[
        Literal["QB", "RB", "WR", "TE", "K"] | None, Field(description="Default: all positions")
    ] = None,
    limit: Annotated[int, Field(ge=1, le=25, description="How many players to return")] = 10,
) -> dict[str, Any]:
    """Find players nobody in the league has rostered, for waiver and pickup questions.

    Ordered by total points over the last three weeks, so check targets, carries and snap_pct
    for whether that is likely to last. Pass a position when the user has a specific need.
    """
    try:
        return queries.free_agents(position, limit)
    except queries.LookupFailed as error:
        raise ToolError(str(error)) from error


@mcp.tool(title="Compare players", annotations=READ_ONLY)
def compare_players(
    players: Annotated[
        list[str],
        Field(min_length=2, max_length=6, description="Player names or Sleeper player_ids"),
    ],
) -> dict[str, Any]:
    """Compare 2 to 6 named players side by side for this week.

    Use this for "X or Y?" questions. Returns form, usage, injury, this week's NFL game, the
    last five scores, and which fantasy team has each player (null means a free agent). A game
    has `weather` only if bad weather is forecast. For
    the user's whole lineup use get_roster; for one player's full history, get_player_stats.
    """
    try:
        return queries.compare(players)
    except queries.LookupFailed as error:
        raise ToolError(str(error)) from error


@mcp.tool(title="Draft grades", annotations=READ_ONLY)
def grade_draft(
    team: Annotated[
        str | None,
        Field(description="Part of a team or manager name, to list all of that team's picks"),
    ] = None,
    season: Season = None,
) -> dict[str, Any]:
    """Rank how well each team drafted, judged by what the picks scored afterwards.

    `value` is a player's season points above a replacement starter at the position, never
    below 0. `over_expected` is that value minus the average for the next full round of
    picks, all players who were still available. A team's score adds up over_expected. Later
    picks usually return less, so most scores are above 0: judge a team by its rank, not by
    whether it is positive. It judges results, not the decision at the time, so injuries
    count against a pick.
    Keepers and team defenses aren't graded.

    Without a team: every team's rank, score, best and worst pick. With one: all its picks.
    """
    try:
        return queries.draft_grades(season, team)
    except queries.LookupFailed as error:
        raise ToolError(str(error)) from error


@mcp.tool(title="Run SQL", annotations=READ_ONLY)
def run_sql(
    sql: Annotated[str, Field(min_length=1, description="One PostgreSQL SELECT statement")],
) -> dict[str, Any]:
    """Run a read-only SQL query, for questions the other tools can't answer.

    Limits: one SELECT (or WITH ... SELECT), 5 seconds, 200 rows. Aggregate and filter in SQL.

    Main tables:
    - player_week_stats (player_id, player_display_name, position, season, week, team,
      opponent_team, targets, receptions, receiving_yards, carries, rushing_yards, ...)
    - league_player_points (league_id, season, week, gsis_id, points): use for fantasy points
    - team_week_stats, games, snap_counts, injuries, weekly_rosters, depth_charts, players
    - leagues, league_users, league_rosters, matchups, matchup_players, transactions, drafts,
      draft_picks, sleeper_players

    Two kinds of player ID: gsis_id (called player_id in player_week_stats) and Sleeper's
    player_id in the league tables. player_map (sleeper_id, gsis_id) links them.
    league_player_points covers every season under each league's rules, so filter on one
    league_id. Look up other columns in information_schema.columns.
    """
    try:
        return queries.run_sql(sql)
    except queries.LookupFailed as error:
        raise ToolError(str(error)) from error
