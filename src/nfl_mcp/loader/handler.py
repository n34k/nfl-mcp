"""AWS Lambda entry point for the daily load."""

import logging
import os

import boto3  # included in the Lambda Python runtime; a dev dependency locally

from .run import run

logging.getLogger().setLevel(logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)


def read_parameter(ssm, name: str) -> str:
    return ssm.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]


def handler(event, context):
    # The environment holds only the parameters' names. The values stay in Parameter Store.
    ssm = boto3.client("ssm")
    results = run(
        read_parameter(ssm, os.environ["DATABASE_URL_PARAMETER"]),
        read_parameter(ssm, os.environ["SLEEPER_USERNAME_PARAMETER"]),
    )
    if results["failed"]:
        # Raising marks the invocation as failed, which is what an alarm watches.
        raise RuntimeError(f"load finished with failures: {results}")
    return results
