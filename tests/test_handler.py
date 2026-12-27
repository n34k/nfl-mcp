"""The Lambda entry point, with Parameter Store and the load itself faked."""

import pytest

from nfl_mcp.loader import handler as module


class FakeSSM:
    values = {"/demo/url": "made-up-url", "/demo/user": "made-up-user"}

    def get_parameter(self, Name, WithDecryption):
        assert WithDecryption
        return {"Parameter": {"Value": self.values[Name]}}


@pytest.fixture
def load(monkeypatch):
    calls = []
    results = {"ok": 3, "skipped": 0, "failed": 0}
    monkeypatch.setenv("DATABASE_URL_PARAMETER", "/demo/url")
    monkeypatch.setenv("SLEEPER_USERNAME_PARAMETER", "/demo/user")
    monkeypatch.setattr(module.boto3, "client", lambda service: FakeSSM())
    monkeypatch.setattr(module, "run", lambda *args: calls.append(args) or results)
    return calls, results


def test_passes_the_stored_values_to_the_load(load):
    calls, results = load
    assert module.handler({}, None) == results
    assert calls == [("made-up-url", "made-up-user")]


def test_a_failed_part_fails_the_invocation(load):
    load[1]["failed"] = 1
    with pytest.raises(RuntimeError, match="failures"):
        module.handler({}, None)
