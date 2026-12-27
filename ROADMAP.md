# Roadmap: NFL fantasy MCP

**Goal:** ask Claude about my Sleeper league (who to start, who to pick up, who drafted best) and get answers from NFL stats that refresh daily.

**Equal goal:** Nick learns AWS and MCP by building those parts. Claude coaches: concept, skeleton, hints, review.

**Status:** Phases 0 to 2 are done. Phase 3 was cut short after a practice Lambda. Phase 4: the loader runs on AWS on a daily schedule, with an email alarm; the first scheduled run is due 2026-12-27. Next: Phase 5. Started 2026-12-24.

```
EventBridge Scheduler (daily) -> Loader Lambda -> Neon Postgres
                                   ^ nflverse files, Sleeper API
Claude -> API Gateway HTTP API -> MCP Lambda -> Neon (read-only) + live Sleeper
   \-> Cognito login (issues the token the MCP Lambda checks)
```

| Setting | Value |
|---|---|
| Language | Python |
| AWS region / CLI profile | `us-east-2` / `nfl-mcp` |
| Neon branch | `production` (project IDs are in `CLAUDE.local.md`, not in git) |
| Seasons | 2022 to now |

Tick steps as they finish. Record changes of approach in the decision log at the bottom.

---

## Phase 0: Setup

**You'll learn:** what the AWS CLI is, how a profile and temporary credentials work, what a region is.

- [x] **Claude** Create the git repo, `.gitignore`, `CLAUDE.md` and this roadmap
- [x] **Nick** Install `uv` and the AWS CLI
- [x] **Nick** Log in with `aws login`
- [x] **Nick** Run the Agent Toolkit wizard
- [x] **Claude** Point the `aws-mcp` server at the `nfl-mcp` profile, then verify the toolkit
- [x] **Nick** Restart Claude Code
- [x] **Claude** Check that the AWS plan includes every service we need
- [x] **Nick** Create a small AWS Budget alert
- [x] **Nick** Install the SAM CLI

**Checkpoint:** why does `aws login` give you credentials that expire, instead of a permanent key?

**Done when:** `aws sts get-caller-identity --profile nfl-mcp` returns your identity, and the toolkit lists its skills.

## Phase 1: Data in Neon

**You'll learn:** database roles, and why a daily load must be safe to run twice.

- [x] **Nick** Give Claude your Sleeper username
- [x] **Nick** Sign in to the Neon CLI
- [x] **Claude** Link the project and check its region
- [x] **Claude** Create the schema, plus loader and read-only roles
- [x] **Claude** Load nflverse: player and team weekly stats, games, snaps, injuries, rosters, depth charts, player IDs
- [x] **Claude** Load Sleeper: leagues, rosters, matchups, transactions, drafts
- [x] **Claude** Match Sleeper players to nflverse players and report any misses
- [x] **Claude** Calculate points with the league's own scoring rules
- [x] **Claude** Backfill 2022 to now

**Checkpoint:** why does the MCP server get a different database role from the loader?

**Done when:** calculated points match Sleeper's for several past weeks, every rostered player is matched, loading twice changes nothing, and a truncated file is rejected.

## Phase 2: MCP server on your Mac

**You'll learn:** what an MCP tool is, how its description steers Claude, stdio versus HTTP.

- [x] **Claude** Build `get_league_overview` as a worked example
- [x] **Claude** Write and test the queries behind the other tools (`queries.py`)
- [x] **Claude** `get_roster`
- [x] **Claude** `get_player_stats`
- [x] **Claude** `get_matchup`
- [x] **Claude** `find_free_agents`
- [x] **Claude** `compare_players`
- [x] **Claude** `grade_draft`
- [x] **Claude** `run_sql` (read-only role, 5-second timeout, row cap)
- [x] **Nick** Try each tool in MCP Inspector, then connect Claude Code

**Checkpoint:** Claude never sees your code. What does it use to decide which tool to call?

**Done when:** Claude Code answers "Who should I start this week?" with numbers that match Sleeper, and an `INSERT` through `run_sql` fails.

## Phase 3: Your first Lambda, by hand

**You'll learn:** function, event, IAM role, trigger, logs.

- [x] **Nick** Create a hello-world Lambda in the AWS console and invoke it
- [ ] **Nick** Find its output in CloudWatch Logs
- [ ] **Nick** Read its IAM role and explain what it allows
- [ ] **Nick** Add a schedule and watch it fire
- [ ] **Nick** Delete the function, schedule, role and logs

**Checkpoint:** what is the difference between permission *to call* a Lambda and permission a Lambda *has*?

**Done when:** you saw a scheduled run in the logs, and everything is cleaned up.

## Phase 4: Daily refresh on AWS

**You'll learn:** infrastructure as code, least-privilege permissions, storing secrets.

- [x] **Nick** Store the loader's database URL in SSM Parameter Store (the read-only one follows in Phase 5)
- [x] **Both** Define the loader Lambda in `template.yaml`
- [x] **Nick** `sam build`, `sam deploy`, invoke it, read the logs
- [x] **Claude** Schedule it for 8:30 AM New York time
- [x] **Claude** Add an alarm that emails you when it fails

**Checkpoint:** what would go wrong if the database URL lived in `template.yaml`?

**Done when:** the next morning, `load_runs` shows a successful scheduled run.

## Phase 5: MCP server on AWS, with login

**You'll learn:** API Gateway, OAuth, access tokens, how Claude discovers where to log in.

- [ ] **Nick** Add the MCP Lambda and API; it rejects everyone at first
- [ ] **Nick** Redeploy with the API's own URL as a parameter
- [ ] **Nick** Set up Cognito: sign-up off, one user, MFA, app client for Claude
- [ ] **Nick** Write the token check in `auth.py`
- [ ] **Nick** Serve the metadata that tells Claude where to log in
- [ ] **Claude** Write the bad-token tests

**Known risk:** Cognito may not advertise a login feature (PKCE S256) that Claude expects. Backup: our server publishes that metadata itself.

**Checkpoint:** a token has a valid signature. Why isn't that enough to let it in?

**Done when:** missing, tampered, expired, wrong-type and wrong-audience tokens all get 401, and your login works.

## Phase 6: Connect Claude

**You'll learn:** the whole request path, end to end.

- [ ] **Nick** Add the custom connector in claude.ai and log in
- [ ] **Nick** Ask real league questions on web and phone
- [ ] **Both** Improve tool descriptions where Claude picks the wrong tool
- [ ] **Nick** Check the AWS bill after a few days

**Checkpoint:** trace "Who should I start?" from your phone to Neon and back.

**Done when:** start/sit, pickup and draft questions all get correct answers from your phone.

---

## Later ideas

- Play-by-play data (red-zone usage and similar)
- A projections source; nflverse has none, so advice rests on recent form, matchups, injuries and betting lines
- Trade analysis

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-12-24 | Build the MCP server locally before AWS | Usable during this season's fantasy playoffs |
| 2026-12-24 | Skip play-by-play in v1 | About 80 MB per season, and not needed for these questions |
| 2026-12-24 | Public GitHub repo, with a secret scan before every commit | Shareable, while IDs and secrets stay out of git |
| 2026-12-24 | Use only the link and skills parts of Neon's setup prompt | The rest is for Node apps; we only need Postgres |
| 2026-12-24 | Team defenses are not scored from NFL stats | The current league has no defense slot; Sleeper's own points are stored for older leagues |
| 2026-12-24 | Reject player ID matches when the names have nothing in common | The public ID lists contain a few wrong links |
| 2026-12-24 | Skip Neon's agent skills | We only use plain Postgres, so they add little |
| 2026-12-24 | In Phase 2, Claude writes the SQL and Nick writes the MCP tools, including all of `run_sql` | Keeps Nick's time on MCP |
| 2026-12-24 | Use v2 of the official `mcp` package | It is current; its `MCPServer` class was called `FastMCP` in v1 |
| 2026-12-24 | Read current rosters and matchups live from Sleeper, with the database as backup | The database is only as fresh as the last load |
| 2026-12-25 | Claude wrote the remaining Phase 2 tools after all | Nick had the idea of how tools work and asked for the rest |
| 2026-12-25 | Draft grades compare a pick only with the next full round of picks | Nick pointed out that players already taken were never an option |
| 2026-12-25 | Start/sit tools fetch Open-Meteo forecasts for outdoor games and return weather only when it is bad | Nick asked for it; good weather is noise. nflverse has no forecasts |
| 2026-12-26 | Cut Phase 3 short after the practice Lambda | Nick was ready for the real one; roles, logs and schedules are covered in Phase 4 |
| 2026-12-26 | The loader reads its secrets from Parameter Store when it runs | The template and the Lambda settings then hold only parameter names |
