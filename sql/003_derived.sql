-- Tables calculated from the source data, plus the load log.

-- Fantasy points for every nflverse player-week under each league's own scoring rules.
create table if not exists league_player_points (
    league_id text not null references leagues on delete cascade,
    season integer not null,
    week integer not null,
    gsis_id text not null,
    points numeric not null,
    primary key (league_id, season, week, gsis_id)
);
create index if not exists league_player_points_player_idx on league_player_points (gsis_id);

create table if not exists load_runs (
    id bigint generated always as identity primary key,
    run_id uuid not null,
    dataset text not null,
    season integer,
    status text not null check (status in ('ok', 'skipped', 'failed')),
    row_count integer,
    source_updated_at timestamptz,
    message text,
    started_at timestamptz not null,
    finished_at timestamptz not null default now()
);
create index if not exists load_runs_dataset_idx on load_runs (dataset, finished_at desc);
