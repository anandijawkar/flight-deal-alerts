"""Load and validate config.yaml into typed structures."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml

CabinClass = Literal["economy", "premium_economy", "business", "first"]


@dataclass(frozen=True)
class RegionDestination:
    region: str
    airports: list[str]
    max_budget_usd: float
    steal_threshold_usd: float

    def budget_for_airport(self, iata: str) -> tuple[float, float]:
        _ = iata
        return self.max_budget_usd, self.steal_threshold_usd


@dataclass(frozen=True)
class SearchWindow:
    min_months_out: int
    max_months_out: int
    trip_lengths_days: list[int]


@dataclass(frozen=True)
class ItineraryFilters:
    cabin_class: CabinClass
    max_stops: int
    max_layover_hours: float


@dataclass(frozen=True)
class DealRules:
    baseline_rolling_days: int
    min_discount_percent: float
    trust_api_price_insights: bool


@dataclass(frozen=True)
class EmailNotificationConfig:
    enabled: bool
    smtp_host_env: str
    smtp_port_env: str
    smtp_user_env: str
    smtp_password_env: str
    alert_to_env: str
    from_env: str


@dataclass(frozen=True)
class NotificationConfig:
    discord_webhook_env: str
    email: EmailNotificationConfig


@dataclass(frozen=True)
class DatabaseConfig:
    sqlite_path: str


@dataclass(frozen=True)
class AppConfig:
    origins: list[str]
    destinations: list[RegionDestination]
    search_window: SearchWindow
    filters: ItineraryFilters
    deals: DealRules
    database: DatabaseConfig
    notifications: NotificationConfig

    def airport_to_region(self) -> dict[str, RegionDestination]:
        mapping: dict[str, RegionDestination] = {}
        for region in self.destinations:
            for code in region.airports:
                mapping[code.upper()] = region
        return mapping


def _require(data: dict[str, Any], key: str) -> Any:
    if key not in data:
        raise ValueError(f"config.yaml missing required key: {key}")
    return data[key]


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    config_path = Path(path)
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("config.yaml must be a mapping")

    origins = [str(o).upper() for o in _require(raw, "origins")]
    dest_raw = _require(raw, "destinations")
    destinations: list[RegionDestination] = []
    for item in dest_raw:
        destinations.append(
            RegionDestination(
                region=str(item["region"]),
                airports=[str(a).upper() for a in item["airports"]],
                max_budget_usd=float(item["max_budget_usd"]),
                steal_threshold_usd=float(item["steal_threshold_usd"]),
            )
        )

    sw = _require(raw, "search_window")
    search_window = SearchWindow(
        min_months_out=int(sw["min_months_out"]),
        max_months_out=int(sw["max_months_out"]),
        trip_lengths_days=[int(d) for d in sw["trip_lengths_days"]],
    )

    flt = _require(raw, "filters")
    filters = ItineraryFilters(
        cabin_class=str(flt["cabin_class"]).lower(),  # type: ignore[arg-type]
        max_stops=int(flt["max_stops"]),
        max_layover_hours=float(flt["max_layover_hours"]),
    )
    if filters.cabin_class not in (
        "economy",
        "premium_economy",
        "business",
        "first",
    ):
        raise ValueError(f"Invalid cabin_class: {filters.cabin_class}")

    deals_raw = _require(raw, "deals")
    deals = DealRules(
        baseline_rolling_days=int(deals_raw["baseline_rolling_days"]),
        min_discount_percent=float(deals_raw["min_discount_percent"]),
        trust_api_price_insights=bool(deals_raw.get("trust_api_price_insights", True)),
    )

    db_raw = _require(raw, "database")
    database = DatabaseConfig(sqlite_path=str(db_raw["sqlite_path"]))

    notif_raw = _require(raw, "notifications")
    email_raw = notif_raw.get("email") or {}
    notifications = NotificationConfig(
        discord_webhook_env=str(notif_raw.get("discord_webhook_env", "DISCORD_WEBHOOK_URL")),
        email=EmailNotificationConfig(
            enabled=bool(email_raw.get("enabled", False)),
            smtp_host_env=str(email_raw.get("smtp_host_env", "SMTP_HOST")),
            smtp_port_env=str(email_raw.get("smtp_port_env", "SMTP_PORT")),
            smtp_user_env=str(email_raw.get("smtp_user_env", "SMTP_USER")),
            smtp_password_env=str(email_raw.get("smtp_password_env", "SMTP_PASSWORD")),
            alert_to_env=str(email_raw.get("alert_to_env", "ALERT_EMAIL_TO")),
            from_env=str(email_raw.get("from_env", "ALERT_EMAIL_FROM")),
        ),
    )

    return AppConfig(
        origins=origins,
        destinations=destinations,
        search_window=search_window,
        filters=filters,
        deals=deals,
        database=database,
        notifications=notifications,
    )