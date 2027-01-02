"""Read the live Notion ledger and print counts, without any transaction."""

import asyncio
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from maxi.config import NotionSettings  # noqa: E402
from maxi.integrations.notion import (  # noqa: E402
    NotionError,
    NotionLedger,
    create_client,
)


async def main() -> None:
    settings = NotionSettings.from_environment()
    async with create_client(settings) as client:
        ledger = await NotionLedger(client, settings.data_source_id).read()

    transactions = ledger.transactions
    dates = [t.date for t in transactions if t.date is not None]
    print(f"Transactions: {len(transactions)}")
    print(f"Dates: {min(dates)} to {max(dates)}" if dates else "Dates: none")
    print(
        f"Linked to a monthly service: {sum(bool(t.service_ids) for t in transactions)}"
    )
    print(f"Without issues: {sum(not t.issues for t in transactions)}")
    for issue, count in sorted(
        Counter(i for t in transactions for i in t.issues).items()
    ):
        print(f"  {issue}: {count}")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (NotionError, ValueError) as exc:
        sys.exit(f"{type(exc).__name__}: {exc}")
