"""Approved merchant equivalences, and proposals for the owner to review."""

import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Self


class MerchantEquivalenceError(ValueError):
    """The equivalences are contradictory. The message omits the merchant name."""


@dataclass(frozen=True, slots=True)
class MerchantGroup:
    merchant: str
    titles: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MerchantEquivalences:
    """Maps recorded titles to canonical merchants. Titles match exactly."""

    canonical_by_title: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in (*self.canonical_by_title, *self.canonical_by_title.values()):
            if not isinstance(name, str) or not name.strip():
                raise MerchantEquivalenceError("A merchant name is not valid")
        for canonical in self.canonical_by_title.values():
            if self.canonical_by_title.get(canonical, canonical) != canonical:
                raise MerchantEquivalenceError(
                    "A canonical merchant is mapped to another one"
                )
        # A canonical name always belongs to itself, so that entry adds nothing.
        entries = {t: c for t, c in self.canonical_by_title.items() if t != c}
        object.__setattr__(self, "canonical_by_title", MappingProxyType(entries))

    @classmethod
    def from_groups(cls, groups: Iterable[MerchantGroup]) -> Self:
        entries: dict[str, str] = {}
        for group in groups:
            for title in (group.merchant, *group.titles):
                if entries.setdefault(title, group.merchant) != group.merchant:
                    raise MerchantEquivalenceError("A title belongs to two merchants")
        return cls(entries)

    def canonical(self, title: str) -> str:
        return self.canonical_by_title.get(title, title)


def propose_groups(titles: Iterable[str]) -> tuple[MerchantGroup, ...]:
    """Suggest titles that may be one merchant, for the owner to accept or reject.

    Titles are grouped when, ignoring case, accents, and punctuation, they are
    equal or one starts with all the words of the other. This is not proof: a
    merchant and its subscription can look the same. Never apply it unreviewed.
    """
    uses = Counter(titles)
    titles_by_words: defaultdict[tuple[str, ...], list[str]] = defaultdict(list)
    for title in uses:
        if words := _words(title):
            titles_by_words[words].append(title)

    members: defaultdict[tuple[str, ...], list[str]] = defaultdict(list)
    for words, same in titles_by_words.items():
        prefixes = (words[:size] for size in range(1, len(words) + 1))
        root = next(prefix for prefix in prefixes if prefix in titles_by_words)
        members[root].extend(same)

    groups = [
        MerchantGroup(
            min(titles_by_words[root], key=lambda title: (-uses[title], title)),
            tuple(sorted(found)),
        )
        for root, found in members.items()
        if len(found) > 1
    ]
    return tuple(sorted(groups, key=lambda group: group.merchant))


def _words(title: str) -> tuple[str, ...]:
    decomposed = unicodedata.normalize("NFKD", title.casefold())
    plain = (c for c in decomposed if not unicodedata.combining(c))
    return tuple("".join(c if c.isalnum() else " " for c in plain).split())
