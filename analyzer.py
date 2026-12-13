"""Deal detection: baselines, thresholds, and itinerary filters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from config_loader import AppConfig
from db import FlightDatabase, build_alert_hash
from fetcher import FlightOffer

DealReason = Literal[
    "below_baseline",
    "steal_threshold",
    "api_price_insight",
    "under_max_budget",
]


@dataclass(frozen=True)
class DealCandidate:
    offer: FlightOffer
    baseline_price: float | None
    savings_percent: float | None
    reasons: tuple[DealReason, ...]
    region: str
    alert_hash: str


class DealAnalyzer:
    def __init__(self, config: AppConfig, db: FlightDatabase) -> None:
        self.config = config
        self.db = db
        self._airport_regions = config.airport_to_region()

    def passes_itinerary_filters(self, offer: FlightOffer) -> bool:
        f = self.config.filters
        if offer.stops > f.max_stops:
            return False
        if offer.max_layover_hours > f.max_layover_hours:
            return False
        return True

    def evaluate_offer(self, offer: FlightOffer) -> DealCandidate | None:
        if not self.passes_itinerary_filters(offer):
            return None

        region = self._airport_regions.get(offer.destination)
        if region is None:
            return None

        max_budget, steal = region.budget_for_airport(offer.destination)
        if offer.price_usd > max_budget:
            return None

        baseline = self.db.rolling_median_price(
            offer.origin,
            offer.destination,
            rolling_days=self.config.deals.baseline_rolling_days,
        )

        reasons: list[DealReason] = []
        savings_percent: float | None = None

        if baseline is not None and baseline > 0:
            savings_percent = (baseline - offer.price_usd) / baseline * 100.0
            if savings_percent >= self.config.deals.min_discount_percent:
                reasons.append("below_baseline")

        if offer.price_usd <= steal:
            reasons.append("steal_threshold")

        if (
            self.config.deals.trust_api_price_insights
            and offer.price_insight == "low"
        ):
            reasons.append("api_price_insight")

        # Budget pass is required but not alert-worthy alone
        if not reasons:
            return None

        alert_hash = build_alert_hash(offer)
        return DealCandidate(
            offer=offer,
            baseline_price=baseline,
            savings_percent=savings_percent,
            reasons=tuple(dict.fromkeys(reasons)),
            region=region.region,
            alert_hash=alert_hash,
        )

    def find_new_deals(self, offers: list[FlightOffer]) -> list[DealCandidate]:
        deals: list[DealCandidate] = []
        for offer in offers:
            candidate = self.evaluate_offer(offer)
            if candidate is None:
                continue
            if self.db.has_sent_alert(candidate.alert_hash):
                continue
            deals.append(candidate)
        return deals


def format_reasons(reasons: tuple[DealReason, ...]) -> str:
    labels = {
        "below_baseline": f"≥{0}% vs baseline",  # filled by notifier
        "steal_threshold": "At/below steal threshold",
        "api_price_insight": "API marked price as low",
        "under_max_budget": "Under regional budget",
    }
    return ", ".join(labels.get(r, r) for r in reasons)