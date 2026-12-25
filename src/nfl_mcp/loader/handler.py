"""AWS Lambda entry point for the daily load."""

import logging
import os

from .run import run

logging.getLogger().setLevel(logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)


def handler(event, context):
    results = run(os.environ["LOADER_DATABASE_URL"], os.environ["SLEEPER_USERNAME"])
    if results["failed"]:
        # Raising marks the invocation as failed, which is what an alarm watches.
        raise RuntimeError(f"load finished with failures: {results}")
    return results
