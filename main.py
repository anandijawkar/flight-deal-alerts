"""Orchestrate flight price checks, persistence, deal detection, and alerts."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from itertools import product

from analyzer import DealAnalyzer
from config_loader import AppConfig, load_config
from db import FlightDatabase
from fetcher import FlightFetcher, FlightOffer
from notifier import Notifier

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)
logger = logging.getLogger("flight_deals")


def add_months(d: date, months: int) -> date:
    """Add calendar months without external deps."""
    month = d.month - 1 + months
    year = d.year + month // 12
    month = month % 12 + 1
    day = min(d.day, _days_in_month(year, month))
    return date(year, month, day)


def _days_in_month(year: int, month: int) -> int:
    if month == 12:
        next_month = date(year + 1, 1, 1)
    else:
        next_month = date(year, month + 1, 1)
    return (next_month - date(year, month, 1)).days


def generate_search_dates(config: AppConfig, today: date | None = None) -> list[tuple[date, date]]:
    today = today or date.today()
    start = add_months(today, config.search_window.min_months_out)
    end = add_months(today, config.search_window.max_months_out)

    depart_candidates: list[date] = []
    cursor = start
    while cursor <= end:
        depart_candidates.append(cursor)
        cursor += timedelta(days=7)

    pairs: list[tuple[date, date]] = []
    for depart in depart_candidates:
        for trip_len in config.search_window.trip_lengths_days:
            ret = depart + timedelta(days=trip_len)
            pairs.append((depart, ret))
    return pairs


def build_route_matrix(config: AppConfig) -> list[tuple[str, str]]:
    routes: list[tuple[str, str]] = []
    airport_map = config.airport_to_region()
    for origin in config.origins:
        for dest in airport_map:
            routes.append((origin.upper(), dest.upper()))
    return routes


def run_checks(
    config: AppConfig,
    *,
    dry_run: bool = False,
    max_pairs_per_route: int | None = None,
) -> int:
    db = FlightDatabase.from_config(config.database.sqlite_path)
    db.init_schema()

    fetcher = FlightFetcher(mock=dry_run if dry_run else None)
    analyzer = DealAnalyzer(config, db)
    notifier = Notifier(config.notifications, dry_run=dry_run)

    routes = build_route_matrix(config)
    date_pairs = generate_search_dates(config)
    if max_pairs_per_route is not None:
        date_pairs = date_pairs[:max_pairs_per_route]

    all_offers: list[FlightOffer] = []
    checked_at = datetime.now(timezone.utc)

    for origin, destination in routes:
        for depart, ret in date_pairs:
            try:
                offers = fetcher.search_round_trip(
                    origin,
                    destination,
                    depart,
                    ret,
                    cabin_class=config.filters.cabin_class,
                )
                all_offers.extend(offers)
            except Exception as exc:
                logger.error(
                    "Fetch failed %s-%s %s/%s: %s",
                    origin,
                    destination,
                    depart,
                    ret,
                    exc,
                )

    if not all_offers:
        logger.warning("No offers collected")
        return 0

    inserted = db.record_offers(all_offers, checked_at=checked_at)
    logger.info("Stored %s price checks", inserted)

    # Best offer per route/date combo for alerting
    best_by_key: dict[tuple, FlightOffer] = {}
    for offer in all_offers:
        key = (
            offer.origin,
            offer.destination,
            offer.depart_date,
            offer.return_date,
        )
        current = best_by_key.get(key)
        if current is None or offer.price_usd < current.price_usd:
            best_by_key[key] = offer

    deals = analyzer.find_new_deals(list(best_by_key.values()))
    logger.info("Found %s new deal(s) after dedupe", len(deals))

    if deals:
        notifier.notify_deals(deals)
        for deal in deals:
            if not dry_run:
                db.mark_alert_sent(deal.offer, deal.alert_hash)
            else:
                logger.info(
                    "DRY RUN would mark alert sent: %s $%s",
                    deal.alert_hash[:12],
                    deal.offer.price_usd,
                )

    return len(deals)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Flight deal checker")
    parser.add_argument(
        "--config",
        default="config.yaml",
        help="Path to config.yaml (default: config.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Use mock flight data and do not persist alert dedupe",
    )
    parser.add_argument(
        "--max-pairs",
        type=int,
        default=None,
        help="Limit date pairs per route (useful for quick local tests)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = load_config(args.config)

    try:
        deals = run_checks(
            config,
            dry_run=args.dry_run,
            max_pairs_per_route=args.max_pairs,
        )
    except Exception:
        logger.exception("Flight checker failed")
        return 1

    logger.info("Done — %s alert(s)", deals)
    return 0


if __name__ == "__main__":
    sys.exit(main())