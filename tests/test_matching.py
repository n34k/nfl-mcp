from nfl_mcp.loader.matching import match_players, normalize

NFL = [
    ("00-1", "Marvin Example Jr.", "WR", "ARI"),
    ("00-2", "Sam Twin", "RB", "LA"),
    ("00-3", "Alex Same", "WR", "NYG"),
    ("00-4", "Alex Same", "WR", "NYG"),
]


def test_normalize_ignores_suffixes_and_punctuation():
    assert normalize("D'Andre O.-Test III") == normalize("DAndre O Test")


def test_first_source_wins():
    sources = {"a": {"1": "00-1"}, "b": {"1": "00-2"}}
    assert match_players([("1", "Marvin Example", "WR", "ARI")], NFL, sources) == {
        "1": ("00-1", "a")
    }


def test_unknown_id_falls_through_to_name():
    result = match_players([("1", "Marvin Example", "WR", "ARI")], NFL, {"a": {"1": "gone"}})
    assert result == {"1": ("00-1", "name")}


def test_team_codes_are_translated():
    assert match_players([("9", "Sam Twin", "RB", "LAR")], NFL, {}) == {"9": ("00-2", "name")}


def test_ambiguous_name_is_not_guessed():
    assert match_players([("9", "Alex Same", "WR", "NYG")], NFL, {}) == {}


def test_id_pointing_at_someone_else_is_rejected():
    assert match_players([("1", "Other Person", "WR", None)], NFL, {"a": {"1": "00-1"}}) == {}


def test_accents_and_position_differences_still_match():
    result = match_players([("9", "Sám Twin", "FB", "LAR")], NFL, {})
    assert result == {"9": ("00-2", "name")}
