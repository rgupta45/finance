"""Worker entry point: `python -m finance.jobs.worker --queues fast,alert --concurrency 8`.

Used instead of the stock `procrastinate worker` command so worker logs go through the
same JSON format and redaction filter as the API (LLD 3.8).
"""

import argparse
import asyncio

from finance.core.config import get_config
from finance.core.logging import configure_logging
from finance.core.queue import ALL_QUEUES, app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queues", default=",".join(ALL_QUEUES))
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args(argv)
    queues = [q for q in args.queues.split(",") if q]
    unknown = set(queues) - set(ALL_QUEUES)
    if unknown:
        parser.error(f"unknown queues: {sorted(unknown)}")

    config = get_config()
    configure_logging(config.log_level, json_output=config.log_json)

    async def run() -> None:
        async with app.open_async():
            await app.run_worker_async(queues=queues, concurrency=args.concurrency)

    asyncio.run(run())


if __name__ == "__main__":
    main()
