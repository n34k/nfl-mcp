"""Command line: nfl-mcp migrate | roles | backfill | daily | serve."""

import argparse
import logging
import os
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[2]


def migrate() -> None:
    with psycopg.connect(os.environ["DATABASE_URL_UNPOOLED"]) as conn:
        for path in sorted((ROOT / "sql").glob("*.sql")):
            conn.execute(path.read_text())
            print("applied", path.name)


def _with_login(url: str, user: str, password: str) -> str:
    parts = urlsplit(url)
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit(parts._replace(netloc=f"{user}:{password}@{host}"))


def create_roles() -> None:
    """Create the loader and read-only logins and save their URLs to .env."""
    env_file = ROOT / ".env"
    if "LOADER_DATABASE_URL" in env_file.read_text():
        sys.exit("roles already set up in .env")
    passwords = {"nfl_loader": secrets.token_urlsafe(32), "nfl_reader": secrets.token_urlsafe(32)}
    with psycopg.connect(os.environ["DATABASE_URL_UNPOOLED"]) as conn:
        for role, password in passwords.items():
            conn.execute(
                sql.SQL("create role {} login password {}").format(
                    sql.Identifier(role), sql.Literal(password)
                )
            )
            conn.execute(sql.SQL("grant usage on schema public to {}").format(sql.Identifier(role)))
        conn.execute(
            "grant select, insert, update, delete on all tables in schema public to nfl_loader"
        )
        conn.execute(
            "alter default privileges in schema public "
            "grant select, insert, update, delete on tables to nfl_loader"
        )
        conn.execute("grant select on all tables in schema public to nfl_reader")
        conn.execute(
            "alter default privileges in schema public grant select on tables to nfl_reader"
        )
        conn.execute("alter role nfl_reader set default_transaction_read_only = on")
        conn.execute("alter role nfl_reader set statement_timeout = '5s'")
    loader = _with_login(os.environ["DATABASE_URL_UNPOOLED"], "nfl_loader", passwords["nfl_loader"])
    reader = _with_login(os.environ["DATABASE_URL"], "nfl_reader", passwords["nfl_reader"])
    with env_file.open("a") as f:
        f.write(f"\nLOADER_DATABASE_URL={loader}\nMCP_DATABASE_URL={reader}\n")
    print("created nfl_loader and nfl_reader; URLs saved to .env")


def main() -> None:
    parser = argparse.ArgumentParser(prog="nfl-mcp")
    parser.add_argument("command", choices=["migrate", "roles", "backfill", "daily", "serve"])
    command = parser.parse_args().command
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    if command == "migrate":
        migrate()
    elif command == "roles":
        create_roles()
    elif command == "serve":
        from .server import mcp

        mcp.run()  # stdio: stdout carries MCP messages, so never print() in the server
    else:
        # Imported here so the MCP server doesn't load polars.
        from .loader.run import run

        results = run(
            os.environ["LOADER_DATABASE_URL"],
            os.environ["SLEEPER_USERNAME"],
            backfill=command == "backfill",
        )
        print(results)
        sys.exit(1 if results["failed"] else 0)
