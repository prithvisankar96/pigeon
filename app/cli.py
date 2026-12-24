"""python -m app.cli <command>. The Makefile wraps every command."""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "fontTools", "apscheduler", "weasyprint"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(prog="price-watch")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="load config into the database")
    p = sub.add_parser("worker", help="run the scheduler")
    p.add_argument("--platforms", nargs="*", help="only these platforms")
    p.add_argument("--minutes", type=float, help="stop after this long")
    p = sub.add_parser("check", help="one live check per platform; stores nothing")
    p.add_argument("--platforms", nargs="*")
    p.add_argument("--sku")
    p.add_argument("--screenshots", action="store_true")
    p = sub.add_parser("report", help="build and send the weekly report")
    p.add_argument("--simulated", action="store_true", help="report on simulator data")
    p.add_argument("--week-of", help="any date in the week to cover, YYYY-MM-DD; default is last week")
    p = sub.add_parser("evidence", help="build an evidence pack PDF")
    p.add_argument("episode", type=int)
    p = sub.add_parser("accept", help="mark a suspect observation as a real price")
    p.add_argument("observation", type=int)
    p = sub.add_parser("trial", help="measure a vendor on one platform; needs no database")
    p.add_argument("platform", choices=["amazon", "flipkart", "blinkit", "zepto"])
    p.add_argument("--url", action="append", help="product link to use instead of config/skus.csv; repeatable")
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--pincodes", type=int, help="how many pincodes; default 1 for marketplaces, 5 for quick commerce")
    p.add_argument("--direct", action="store_true", help="ignore the vendor and use this machine's own connection")
    p = sub.add_parser("suggest", help="find candidate listings for a product name")
    p.add_argument("name")
    args = parser.parse_args(argv)

    if args.command == "trial":
        from app.trial import run_trial
        sys.exit(0 if asyncio.run(run_trial(args.platform, args.url, args.rounds, args.pincodes, args.direct)) else 1)

    from app.db.session import session_scope
    if args.command == "seed":
        from app.seed import seed_all
        with session_scope() as s:
            print(seed_all(s))
    elif args.command == "worker":
        from app.scheduler import Worker
        asyncio.run(Worker(platforms=args.platforms).run_forever(args.minutes * 60 if args.minutes else None))
    elif args.command == "check":
        from app.scheduler import smoke_check
        ok = asyncio.run(smoke_check(args.platforms, args.sku, args.screenshots))
        sys.exit(0 if ok else 1)
    elif args.command == "suggest":
        from sqlalchemy import select
        from app.config import get_settings
        from app.db.models import Location
        from app.suggest import print_suggestions, suggest
        with session_scope() as s:
            location = s.scalar(select(Location).where(Location.is_marketplace_default))
        print_suggestions(asyncio.run(suggest(args.name, location, get_settings().fetch.get("headless", True))))
    elif args.command == "report":
        from app.reports.weekly import run_from_cli
        with session_scope() as s:
            print(run_from_cli(s, simulated=args.simulated, week_of=args.week_of))
    elif args.command == "evidence":
        from app.config import ROOT, get_settings
        from app.evidence import get_store
        from app.reports.evidence_pack import build_and_store
        with session_scope() as s:
            pdf = build_and_store(s, args.episode, get_settings(), get_store())
        path = ROOT / "out" / f"evidence_pack_{args.episode}.pdf"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(pdf)
        print(f"Wrote {path}")
    elif args.command == "accept":
        from app.alerts.service import AlertService, channels_from_env
        from app.config import get_settings
        from app.evidence import get_store
        from app.pipeline import Pipeline
        with session_scope() as s:
            alerts = AlertService(s, get_settings(), channels_from_env())
            out = Pipeline(s, get_settings(), get_store(), alerts).accept_suspect(args.observation)
        print("Accepted. " + ("The next check will confirm the price change."
                              if out.detection.candidate else "It is now the baseline price."))


if __name__ == "__main__":
    main()
