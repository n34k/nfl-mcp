-- Sleeper fantasy league tables.

create table if not exists sleeper_players (
    player_id text primary key,
    full_name text,
    position text,
    fantasy_positions text[],
    team text,
    status text,
    active boolean,
    injury_status text,
    injury_body_part text,
    injury_notes text,
    practice_participation text,
    depth_chart_position text,
    depth_chart_order integer,
    age integer,
    years_exp integer,
    search_rank integer,
    gsis_id text
);

-- One row per matched player: links Sleeper data to nflverse data.
create table if not exists player_map (
    sleeper_id text primary key,
    gsis_id text not null,
    method text not null
);
create index if not exists player_map_gsis_idx on player_map (gsis_id);

create table if not exists leagues (
    league_id text primary key,
    season integer not null,
    name text not null,
    status text,
    previous_league_id text,
    total_rosters integer,
    roster_positions text[],
    settings jsonb not null,
    scoring_settings jsonb not null
);

create table if not exists league_users (
    league_id text not null references leagues on delete cascade,
    user_id text not null,
    display_name text,
    team_name text,
    is_me boolean not null default false,
    primary key (league_id, user_id)
);

create table if not exists league_rosters (
    league_id text not null references leagues on delete cascade,
    roster_id integer not null,
    owner_id text,
    players text[],
    starters text[],
    reserve text[],
    keepers text[],
    wins integer,
    losses integer,
    ties integer,
    points_for numeric,
    points_against numeric,
    max_points_for numeric,
    waiver_position integer,
    waiver_budget_used integer,
    primary key (league_id, roster_id)
);

create table if not exists matchups (
    league_id text not null references leagues on delete cascade,
    week integer not null,
    roster_id integer not null,
    matchup_id integer,
    points numeric,
    primary key (league_id, week, roster_id)
);

create table if not exists matchup_players (
    league_id text not null references leagues on delete cascade,
    week integer not null,
    roster_id integer not null,
    player_id text not null,
    points numeric,
    is_starter boolean not null,
    primary key (league_id, week, roster_id, player_id)
);
create index if not exists matchup_players_player_idx on matchup_players (player_id);

create table if not exists transactions (
    league_id text not null references leagues on delete cascade,
    transaction_id text not null,
    week integer not null,
    type text,
    status text,
    created_at timestamptz,
    roster_ids integer[],
    adds jsonb,
    drops jsonb,
    draft_picks jsonb,
    settings jsonb,
    primary key (league_id, transaction_id)
);

create table if not exists drafts (
    draft_id text primary key,
    league_id text not null references leagues on delete cascade,
    type text,
    status text,
    rounds integer,
    started_at timestamptz
);

create table if not exists draft_picks (
    draft_id text not null references drafts on delete cascade,
    pick_no integer not null,
    round integer not null,
    draft_slot integer,
    roster_id integer,
    picked_by text,
    player_id text,
    is_keeper boolean not null default false,
    primary key (draft_id, pick_no)
);
