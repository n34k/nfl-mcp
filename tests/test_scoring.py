from nfl_mcp.loader.scoring import unsupported_rules


def test_defense_and_zero_rules_are_ignored():
    assert unsupported_rules({"rec": 1, "sack": 1, "pts_allow_0": 10, "mystery": 0}) == []


def test_unknown_active_rule_is_reported():
    assert unsupported_rules({"rec": 1, "bonus_mystery": 2}) == ["bonus_mystery"]
