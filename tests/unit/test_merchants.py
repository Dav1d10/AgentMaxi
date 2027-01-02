import pytest

from maxi.domain.merchants import (
    MerchantEquivalenceError,
    MerchantEquivalences,
    MerchantGroup,
    propose_groups,
)


def test_only_mapped_titles_change_merchant() -> None:
    table = MerchantEquivalences.from_groups(
        [MerchantGroup("Cafe Sol", ("Cafe Sol", "Cafe Sol Norte"))]
    )

    assert table.canonical("Cafe Sol Norte") == "Cafe Sol"
    assert table.canonical("Cafe Sol") == "Cafe Sol"
    assert table.canonical("Cafe Sol Sur") == "Cafe Sol Sur"
    assert table.canonical("cafe sol norte") == "cafe sol norte"


def test_entries_cannot_change_after_validation() -> None:
    entries = {"A1": "A"}
    table = MerchantEquivalences(entries)
    entries["A"] = "B"

    assert table.canonical("A") == "A"


@pytest.mark.parametrize(
    "groups",
    [
        [MerchantGroup("A", ("X",)), MerchantGroup("B", ("X",))],
        [MerchantGroup("A", ("B",)), MerchantGroup("B", ("C",))],
        [MerchantGroup("A", (" ",))],
    ],
)
def test_contradictory_groups_are_rejected(groups: list[MerchantGroup]) -> None:
    with pytest.raises(MerchantEquivalenceError):
        MerchantEquivalences.from_groups(groups)


def test_a_chain_of_merchants_is_rejected() -> None:
    with pytest.raises(MerchantEquivalenceError):
        MerchantEquivalences({"A": "B", "B": "C"})


def test_proposals_group_similar_titles_under_the_most_used_name() -> None:
    titles = [
        "CAFÉ SOL",
        "Cafe Sol",
        "Cafe Sol",
        "Cafe Sol - Norte",
        "Cafe Solar",
        "Luna",
        "***",
    ]

    assert propose_groups(titles) == (
        MerchantGroup("Cafe Sol", ("CAFÉ SOL", "Cafe Sol", "Cafe Sol - Norte")),
    )
