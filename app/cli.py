"""python -m app.cli <command>. The Makefile wraps every command."""
from __future__ import annotations

import argparse
import logging


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="price-watch")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="load config into the database")
    args = parser.parse_args(argv)

    from app.db.session import session_scope
    if args.command == "seed":
        from app.seed import seed_all
        with session_scope() as s:
            print(seed_all(s))


if __name__ == "__main__":
    main()
