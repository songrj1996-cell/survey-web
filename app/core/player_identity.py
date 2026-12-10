"""Comparison keys for player IDs; source values remain available for audit/export."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Generic, TypeVar

Candidate = TypeVar("Candidate")

# Explicit formatting-only allowlist. Do not remove punctuation, internal spaces,
# joiners, leading zeros, or coerce numeric text: those can distinguish real IDs.
_INVISIBLE_FORMATTING = dict.fromkeys(map(ord, "\u200b\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067\u2068\u2069\ufeff"))


def player_identity_key(value: str) -> str:
    return str(value).translate(_INVISIBLE_FORMATTING).strip()


def _leading_zero_key(player_key: str) -> str:
    if player_key.isascii() and player_key.isdigit():
        return player_key.lstrip("0") or "0"
    return ""


class PlayerIdentityIndex(Generic[Candidate]):
    """Roster candidates by exact ID and, on a miss, by ASCII digits."""

    def __init__(self, entries: Iterable[tuple[str, Candidate]]) -> None:
        self._exact: dict[str, list[Candidate]] = defaultdict(list)
        self._numeric: dict[str, list[Candidate]] = defaultdict(list)
        for value, entry in entries:
            key = player_identity_key(value)
            if key:
                self._exact[key].append(entry)
            numeric_key = _leading_zero_key(key)
            if numeric_key:
                self._numeric[numeric_key].append(entry)

    def matches(self, value: str, *, accept: Callable[[Candidate], bool] | None = None) -> list[Candidate]:
        """Return all exact matches in scope, or all numeric alternatives on a miss."""
        key = player_identity_key(value)
        exact = self._exact.get(key, [])
        if accept is not None:
            exact = [entry for entry in exact if accept(entry)]
        if exact:
            return exact

        numeric_key = _leading_zero_key(key)
        if not numeric_key:
            return []
        fallback = self._numeric.get(numeric_key, [])
        return fallback if accept is None else [entry for entry in fallback if accept(entry)]
