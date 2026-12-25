"""Compare player names and team codes across Sleeper and nflverse."""

import re
import unicodedata

# Sleeper and nflverse disagree on a few team codes.
TEAM_CODES = {"LAR": "LA", "JAC": "JAX", "WSH": "WAS", "OAK": "LV"}

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}


def name_parts(name: str | None) -> list[str]:
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    words = re.sub(r"[^a-z ]", "", plain.lower().replace("-", " ")).split()
    return words[:1] + [w for w in words[1:] if w not in SUFFIXES]


def normalize(name: str | None) -> str:
    return "".join(name_parts(name))


def same_person(a: str | None, b: str | None) -> bool:
    """Whether two names could be one player: they share a word, or match when joined up."""
    return bool(set(name_parts(a)) & set(name_parts(b))) or normalize(a) == normalize(b)
