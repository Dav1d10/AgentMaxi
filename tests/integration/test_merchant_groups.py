import importlib.util
import json
import subprocess
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest

from maxi.domain.merchants import MerchantEquivalences
from maxi.domain.transactions import Ledger, Transaction

SCRIPT = Path(__file__).parents[2] / "scripts" / "merchant_groups.py"


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("merchant_groups", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    async def read_ledger() -> Ledger:
        titles = ("Cafe Sol", "Cafe Sol Norte", "Luna", None)
        records = tuple(
            Transaction(
                page_id=str(number),
                url="https://notion.example",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
                merchant=title,
                amount=Decimal(1),
                date=date(2026, 1, 1),
                end_date=None,
                categories=(),
                cards=(),
                service_ids=(),
            )
            for number, title in enumerate(titles)
        )
        return Ledger(records, datetime(2027, 1, 1, tzinfo=UTC))

    monkeypatch.setattr(module, "read_ledger", read_ledger)
    return module


@pytest.fixture
def stored(script: ModuleType, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Replace DynamoDB with a dictionary."""
    content: dict[str, object] = {}

    class FakeTable:
        def __init__(self, client: object, name: str) -> None:
            self.name = name

        def save(self, equivalences: MerchantEquivalences, *, replace: bool) -> None:
            content[self.name] = equivalences

        def read(self) -> object:
            return content[self.name]

    monkeypatch.setattr(script.merchant_table, "create_client", object)
    monkeypatch.setattr(script.merchant_table, "MerchantTable", FakeTable)
    return content


@pytest.fixture
def path(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)  # noqa: S603, S607
    (tmp_path / ".gitignore").write_text("private/\n")
    return tmp_path / "private" / "groups.json"


def test_default_file_is_ignored_by_git(script: ModuleType) -> None:
    command = ["git", "-C", str(SCRIPT.parent), "check-ignore", "-q"]
    result = subprocess.run([*command, str(script.DEFAULT_FILE)])  # noqa: S603

    assert result.returncode == 0


def test_proposal_is_stored_only_after_approval(
    script: ModuleType, stored: dict[str, object], path: Path
) -> None:
    script.main(["propose", "--file", str(path)])

    proposal = json.loads(path.read_text())
    assert proposal == {
        "approved": False,
        "groups": [{"merchant": "Cafe Sol", "titles": ["Cafe Sol", "Cafe Sol Norte"]}],
        "ungrouped": ["Luna"],
    }
    assert path.stat().st_mode & 0o077 == 0

    store = ["store", "--file", str(path), "--table", "synthetic"]
    with pytest.raises(script.GroupsFileError, match="not approved"):
        script.main(store)
    assert stored == {}

    path.write_text(json.dumps(proposal | {"approved": True}))
    script.main(store)
    assert stored == {"synthetic": MerchantEquivalences({"Cafe Sol Norte": "Cafe Sol"})}


def test_proposal_never_replaces_a_file_or_uses_a_tracked_path(
    script: ModuleType, path: Path
) -> None:
    public = path.parents[1] / "groups.json"
    with pytest.raises(script.GroupsFileError, match="does not ignore"):
        script.main(["propose", "--file", str(public)])
    assert not public.exists()

    path.parent.mkdir()
    path.write_text("reviewed")
    with pytest.raises(script.GroupsFileError, match="already exists"):
        script.main(["propose", "--file", str(path)])
    assert path.read_text() == "reviewed"


@pytest.mark.parametrize(
    "content",
    [
        '{"approved": false, "approved": true, "groups": [], "ungrouped": []}',
        '{"approved": "true", "groups": [], "ungrouped": []}',
        '{"approved": true, "groups": []}',
        '{"approved": true, "ungrouped": [], "groups": ['
        '{"merchant": "A", "titles": ["X"]}, {"merchant": "B", "titles": ["X"]}]}',
        "not json",
    ],
)
def test_unclear_approval_is_rejected(
    script: ModuleType, stored: dict[str, object], path: Path, content: str
) -> None:
    path.parent.mkdir()
    path.write_text(content)

    with pytest.raises(script.GroupsFileError):
        script.main(["store", "--file", str(path), "--table", "synthetic"])
    assert stored == {}


def group(merchant: object, *titles: object, **extra: object) -> dict[str, object]:
    return {"merchant": merchant, "titles": list(titles)} | extra


@pytest.mark.parametrize(
    ("groups", "ungrouped", "problems"),
    [
        (
            [group("A", "Private"), group("B", "b", "Private")],
            [],
            [
                "same name in places that contradict each other: "
                "group 1, title 1; group 2, title 2"
            ],
        ),
        (
            [group("A", "Private"), group("Private", "b")],
            [],
            [
                "same name in places that contradict each other: "
                "group 1, title 1; group 2, merchant"
            ],
        ),
        (
            [group("A", "a", "Private"), group("B", " ")],
            ["C", "Private"],
            [
                "same name in places that contradict each other: "
                "group 1, title 2; ungrouped, title 2",
                "blank name: group 2, title 1",
            ],
        ),
        (
            [group("A"), group("B", "b", 7, Private=1), {"titles": []}],
            ["C", None],
            [
                "missing or invalid value: group 2, title 2",
                "unknown or repeated field: group 2",
                "missing or invalid value: group 3, merchant",
                "missing or invalid value: ungrouped, title 2",
            ],
        ),
    ],
)
def test_problems_are_located_without_naming_merchants(
    script: ModuleType,
    tmp_path: Path,
    groups: list[object],
    ungrouped: list[object],
    problems: list[str],
) -> None:
    path = tmp_path / "approved.json"
    path.write_text(
        json.dumps({"approved": True, "groups": groups, "ungrouped": ungrouped})
    )

    with pytest.raises(script.GroupsFileError) as error:
        script.read_approved(path)

    assert str(error.value).split("\n- ") == ["The file has problems:", *problems]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b'{\n"approved": true,\n"groups": ["Private" "x"]}', "line 3, column 22"),
        (b'{\n"approved": true,\n"Private\xff": 1}', "Line 3 is not valid UTF-8"),
        (
            b'{"approved": true, "ungrouped": [], "groups": [{"merchant": "A",'
            b' "titles": [], "titles": ["Private"]}]}',
            "unknown or repeated field: group 1",
        ),
        (b'["Private"]', "missing or invalid value: top level"),
    ],
)
def test_format_errors_are_located(
    script: ModuleType, tmp_path: Path, content: bytes, message: str
) -> None:
    path = tmp_path / "approved.json"
    path.write_bytes(content)

    with pytest.raises(script.GroupsFileError, match=message) as error:
        script.read_approved(path)

    assert "Private" not in str(error.value)
