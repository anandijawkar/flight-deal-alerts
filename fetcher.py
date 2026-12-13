"""RapidAPI Google Flights client with mock mode and resilient HTTP."""

from __future__ import annotations

import hashlib
import logging
import os
import random
import time
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

import httpx

from config_loader import CabinClass

logger = logging.getLogger(__name__)

PriceInsightLevel = Literal["low", "typical", "high", "unknown"]


@dataclass(frozen=True)
class FlightOffer:
    origin: str
    destination: str
    depart_date: date
    return_date: date
    price_usd: float
    airline: str
    stops: int
    max_layover_hours: float
    booking_link: str
    price_insight: PriceInsightLevel
    cabin_class: CabinClass


class FlightFetcher:
    """
    Client for a RapidAPI Google Flights-style endpoint.

    Configure via environment:
      RAPIDAPI_KEY — API key
      RAPIDAPI_HOST — e.g. google-flights2.p.rapidapi.com (placeholder default)
      MOCK_FLIGHTS=1 — return deterministic mock offers (no network)
    """

    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_host: str | None = None,
        mock: bool | None = None,
        timeout_seconds: float = 45.0,
        max_retries: int = 5,
    ) -> None:
        self.api_key = api_key or os.environ.get("RAPIDAPI_KEY", "")
        self.api_host = api_host or os.environ.get(
            "RAPIDAPI_HOST", "google-flights2.p.rapidapi.com"
        )
        if mock is None:
            mock = os.environ.get("MOCK_FLIGHTS", "").strip().lower() in (
                "1",
                "true",
                "yes",
            )
        self.mock = mock
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    def search_round_trip(
        self,
        origin: str,
        destination: str,
        depart_date: date,
        return_date: date,
        *,
        cabin_class: CabinClass = "economy",
        adults: int = 1,
    ) -> list[FlightOffer]:
        if self.mock:
            return self._mock_offers(
                origin, destination, depart_date, return_date, cabin_class
            )

        if not self.api_key:
            raise RuntimeError(
                "RAPIDAPI_KEY is not set. Use MOCK_FLIGHTS=1 for local dry runs."
            )

        path = os.environ.get("RAPIDAPI_FLIGHTS_PATH", "/api/v1/searchFlights")
        params = {
            "from": origin,
            "to": destination,
            "departDate": depart_date.isoformat(),
            "returnDate": return_date.isoformat(),
            "adults": str(adults),
            "travelClass": _cabin_to_api(cabin_class),
            "currency": "USD",
        }
        payload = self._request_json("GET", path, params=params)
        return self._parse_offers(payload, origin, destination, depart_date, return_date, cabin_class)

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"https://{self.api_host}{path}"
        headers = {
            "X-RapidAPI-Key": self.api_key,
            "X-RapidAPI-Host": self.api_host,
        }

        last_error: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                with httpx.Client(timeout=self.timeout_seconds) as client:
                    response = client.request(method, url, headers=headers, params=params)

                if response.status_code == 429:
                    retry_after = response.headers.get("Retry-After")
                    wait = float(retry_after) if retry_after else _backoff_seconds(attempt)
                    logger.warning("Rate limited (429); sleeping %.1fs", wait)
                    time.sleep(wait)
                    continue

                if response.status_code >= 500:
                    wait = _backoff_seconds(attempt)
                    logger.warning(
                        "Server error %s; retry %s/%s in %.1fs",
                        response.status_code,
                        attempt + 1,
                        self.max_retries,
                        wait,
                    )
                    time.sleep(wait)
                    continue

                response.raise_for_status()
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError("Expected JSON object from flights API")
                return data

            except (httpx.HTTPError, ValueError) as exc:
                last_error = exc
                wait = _backoff_seconds(attempt)
                logger.warning(
                    "Request failed (%s); retry %s/%s in %.1fs",
                    exc,
                    attempt + 1,
                    self.max_retries,
                    wait,
                )
                time.sleep(wait)

        raise RuntimeError(f"Flights API request failed after retries: {last_error}")

    def _parse_offers(
        self,
        payload: dict[str, Any],
        origin: str,
        destination: str,
        depart_date: date,
        return_date: date,
        cabin_class: CabinClass,
    ) -> list[FlightOffer]:
        """
        Parse a flexible Google-Flights-like payload.

        Expected (illustrative) shape:
          { "data": { "itineraries": [ { "price": { "raw": 412 }, "legs": [...] } ] } }
        Adjust field names via env if your RapidAPI provider differs.
        """
        itineraries = (
            payload.get("data", {}).get("itineraries")
            or payload.get("itineraries")
            or payload.get("results")
            or []
        )
        offers: list[FlightOffer] = []
        for item in itineraries:
            if not isinstance(item, dict):
                continue
            price_block = item.get("price") or item.get("pricing") or {}
            price = price_block.get("raw") or price_block.get("amount") or item.get("price")
            if price is None:
                continue
            price_usd = float(price)

            airline = (
                item.get("airline")
                or item.get("carrier")
                or _first_carrier_name(item)
                or "Unknown"
            )
            stops = int(item.get("stops") if item.get("stops") is not None else _count_stops(item))
            layover = float(
                item.get("maxLayoverHours")
                or item.get("max_layover_hours")
                or _max_layover_hours(item)
            )
            link = str(
                item.get("bookingLink")
                or item.get("deeplink")
                or item.get("url")
                or item.get("link")
                or ""
            )
            insight_raw = (
                item.get("priceInsight")
                or item.get("price_insight")
                or item.get("insight")
                or "unknown"
            )
            insight = _normalize_insight(insight_raw)

            offers.append(
                FlightOffer(
                    origin=origin.upper(),
                    destination=destination.upper(),
                    depart_date=depart_date,
                    return_date=return_date,
                    price_usd=price_usd,
                    airline=str(airline),
                    stops=stops,
                    max_layover_hours=layover,
                    booking_link=link,
                    price_insight=insight,
                    cabin_class=cabin_class,
                )
            )
        return offers

    def _mock_offers(
        self,
        origin: str,
        destination: str,
        depart_date: date,
        return_date: date,
        cabin_class: CabinClass,
    ) -> list[FlightOffer]:
        seed = int(
            hashlib.sha256(
                f"{origin}{destination}{depart_date}{return_date}".encode()
            ).hexdigest()[:8],
            16,
        )
        rng = random.Random(seed)
        base = 320 + (seed % 280)
        if cabin_class != "economy":
            base *= 1.8

        scenarios = [
            (base * 0.55, 0, 2.5, "low"),
            (base * 0.92, 1, 4.0, "typical"),
            (base * 1.15, 2, 7.5, "high"),
        ]
        airlines = ["Delta", "United", "JetBlue", "Air France", "Lufthansa", "ANA"]
        offers: list[FlightOffer] = []
        for price_mult, stops, layover, insight in scenarios:
            airline = rng.choice(airlines)
            price = round(price_mult + rng.uniform(-15, 15), 2)
            link = (
                f"https://www.google.com/travel/flights?q=Flights%20{origin}%20to%20"
                f"{destination}%20on%20{depart_date.isoformat()}"
            )
            offers.append(
                FlightOffer(
                    origin=origin.upper(),
                    destination=destination.upper(),
                    depart_date=depart_date,
                    return_date=return_date,
                    price_usd=price,
                    airline=airline,
                    stops=stops,
                    max_layover_hours=layover,
                    booking_link=link,
                    price_insight=insight,  # type: ignore[arg-type]
                    cabin_class=cabin_class,
                )
            )
        return offers


def _backoff_seconds(attempt: int) -> float:
    base = min(2**attempt, 32)
    jitter = random.uniform(0, 0.5)
    return base + jitter


def _cabin_to_api(cabin: CabinClass) -> str:
    mapping = {
        "economy": "ECONOMY",
        "premium_economy": "PREMIUM_ECONOMY",
        "business": "BUSINESS",
        "first": "FIRST",
    }
    return mapping[cabin]


def _normalize_insight(value: Any) -> PriceInsightLevel:
    text = str(value).strip().lower()
    if text in ("low", "cheap", "deal"):
        return "low"
    if text in ("typical", "average", "normal"):
        return "typical"
    if text in ("high", "expensive"):
        return "high"
    return "unknown"


def _first_carrier_name(item: dict[str, Any]) -> str | None:
    legs = item.get("legs") or item.get("segments") or []
    for leg in legs:
        if isinstance(leg, dict):
            name = leg.get("carrier") or leg.get("airline")
            if name:
                return str(name)
    return None


def _count_stops(item: dict[str, Any]) -> int:
    legs = item.get("legs") or item.get("segments") or []
    if isinstance(legs, list) and legs:
        return max(0, len(legs) - 1)
    return int(item.get("stopCount") or 0)


def _max_layover_hours(item: dict[str, Any]) -> float:
    layovers = item.get("layovers") or []
    if isinstance(layovers, list) and layovers:
        durations = []
        for lo in layovers:
            if isinstance(lo, dict) and "durationMinutes" in lo:
                durations.append(float(lo["durationMinutes"]) / 60.0)
            elif isinstance(lo, (int, float)):
                durations.append(float(lo) / 60.0)
        if durations:
            return max(durations)
    return float(item.get("maxLayoverMinutes", 0)) / 60.0