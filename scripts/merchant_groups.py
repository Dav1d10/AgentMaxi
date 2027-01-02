"""Propose merchant groups from the ledger, and store the approved ones."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from maxi.config import NotionSettings  # noqa: E402
from maxi.domain.merchants import (  # noqa: E402
    MerchantEquivalences,
    MerchantGroup,
    propose_groups,
)
from maxi.domain.transactions import Ledger  # noqa: E402
from maxi.integrations import merchant_table, notion  # noqa: E402

DEFAULT_FILE = Path(__file__).parents[1] / ".private" / "merchant-groups.json"


class GroupsFileError(Exception):
    """The file cannot be written or used."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Group(_Strict):
    merchant: str
    titles: list[str]


class _GroupsFile(_Strict):
    approved: bool
    groups: list[_Group]
    ungrouped: list[str]


async def read_ledger() -> Ledger:
    settings = NotionSettings.from_environment()
    async with notion.create_client(settings) as client:
        return await notion.NotionLedger(client, settings.data_source_id).read()


def check_path(path: Path) -> None:
    """Accept only a new file that Git ignores, because it names real merchants."""
    if path.exists():
        raise GroupsFileError(f"{path} already exists. Move it or use --file")
    folder = next(parent for parent in path.parents if parent.is_dir())
    command = ["git", "-C", str(folder), "check-ignore", "--quiet", str(path)]
    if subprocess.run(command, capture_output=True).returncode != 0:  # noqa: S603
        raise GroupsFileError(f"Git does not ignore {path}")


def write_proposal(ledger: Ledger, path: Path) -> _GroupsFile:
    titles = [t.merchant for t in ledger.transactions if t.merchant is not None]
    groups = propose_groups(titles)
    grouped = {title for group in groups for title in group.titles}
    proposal = _GroupsFile(
        approved=False,
        groups=[_Group(merchant=g.merchant, titles=list(g.titles)) for g in groups],
        ungrouped=sorted(set(titles) - grouped),
    )
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with open(descriptor, "w", encoding="utf-8") as file:
        json.dump(proposal.model_dump(), file, ensure_ascii=False, indent=2)
        file.write("\n")
    return proposal


def read_approved(path: Path) -> MerchantEquivalences:
    """Read an approved file. Errors say where a problem is, never the merchant."""
    try:
        content = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_mark_repeated_keys
        )
        file = _GroupsFile.model_validate(content)
    except ValidationError as exc:
        raise _invalid(
            [
                _describe(error["type"], error["loc"])
                for error in exc.errors(include_input=False, include_context=False)
            ]
        ) from None
    except json.JSONDecodeError as exc:
        raise GroupsFileError(
            f"The file is not valid JSON. Look at or just before line {exc.lineno}, "
            f"column {exc.colno}"
        ) from None
    except UnicodeDecodeError as exc:
        line = exc.object[: exc.start].count(b"\n") + 1
        raise GroupsFileError(f"Line {line} is not valid UTF-8 text") from None
    if not file.approved:
        raise GroupsFileError("The owner has not approved this file")
    if problems := _find_contradictions(file):
        raise _invalid(problems)
    return MerchantEquivalences.from_groups(
        MerchantGroup(group.merchant, tuple(group.titles)) for group in file.groups
    )


def _invalid(problems: list[str]) -> GroupsFileError:
    return GroupsFileError("\n- ".join(["The file has problems:", *problems]))


def _find_contradictions(file: _GroupsFile) -> list[str]:
    # Every place where a name appears, with the merchant it belongs to there.
    places: defaultdict[str, list[tuple[str | None, str]]] = defaultdict(list)
    for number, group in enumerate(file.groups, 1):
        places[group.merchant].append((group.merchant, f"group {number}, merchant"))
        for position, title in enumerate(group.titles, 1):
            place = f"group {number}, title {position}"
            places[title].append((group.merchant, place))
    for position, title in enumerate(file.ungrouped, 1):
        places[title].append((None, f"ungrouped, title {position}"))

    problems = []
    for name, found in places.items():
        where = "; ".join(place for _, place in found)
        if not name.strip():
            problems.append(f"blank name: {where}")
        elif len({merchant for merchant, _ in found}) > 1:
            problems.append(f"same name in places that contradict each other: {where}")
    return problems


def _describe(kind: str, location: tuple[int | str, ...]) -> str:
    problem = "missing or invalid value"
    if kind == "extra_forbidden":
        # The last part is the field itself, which could be a merchant.
        problem, location = "unknown or repeated field", location[:-1]
    match location:
        case ("groups", int(group), "titles", int(title)):
            place = f"group {group + 1}, title {title + 1}"
        case ("groups", int(group), str(field)):
            place = f"group {group + 1}, {field}"
        case ("groups", int(group)):
            place = f"group {group + 1}"
        case ("ungrouped", int(title)):
            place = f"ungrouped, title {title + 1}"
        case (str(field),):
            place = field
        case _:
            place = "top level of the file"
    return f"{problem}: {place}"


def _mark_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Add an unknown field, so that validation reports where the key repeats."""
    content = dict(pairs)
    return content if len(content) == len(pairs) else content | {"repeated": True}


def main(arguments: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    propose = commands.add_parser(
        "propose", help="write groups for the owner to review"
    )
    store = commands.add_parser("store", help="store a file the owner approved")
    for command in (propose, store):
        command.add_argument("--file", type=Path, default=DEFAULT_FILE)
    store.add_argument("--table", required=True, help="DynamoDB table name")
    store.add_argument(
        "--replace", action="store_true", help="replace the equivalences stored before"
    )
    options = parser.parse_args(arguments)
    path = options.file.resolve()

    if options.command == "propose":
        check_path(path)
        proposal = write_proposal(asyncio.run(read_ledger()), path)
        print(f"Proposed groups: {len(proposal.groups)}")
        print(f"Titles without a group: {len(proposal.ungrouped)}")
        print(f"Review {path} and set approved to true. Nothing was stored.")
        return

    equivalences = read_approved(path)
    table = merchant_table.MerchantTable(merchant_table.create_client(), options.table)
    table.save(equivalences, replace=options.replace)
    if table.read() != equivalences:
        raise GroupsFileError("The stored equivalences do not match the file")
    print(f"Stored equivalences: {len(equivalences.canonical_by_title)}")


if __name__ == "__main__":
    try:
        main()
    except (
        GroupsFileError,
        OSError,
        ValueError,
        merchant_table.MerchantTableError,
        notion.NotionError,
    ) as exc:
        sys.exit(f"{type(exc).__name__}: {exc}")
