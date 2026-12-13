"""Discord webhook and optional email notifications."""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Iterable

import httpx

from analyzer import DealCandidate
from config_loader import NotificationConfig

logger = logging.getLogger(__name__)

DISCORD_GREEN = 0x2ECC71
DISCORD_GOLD = 0xF1C40F


class Notifier:
    def __init__(self, config: NotificationConfig, *, dry_run: bool = False) -> None:
        self.config = config
        self.dry_run = dry_run

    def notify_deals(self, deals: Iterable[DealCandidate]) -> int:
        deal_list = list(deals)
        if not deal_list:
            return 0

        sent = 0
        webhook = os.environ.get(self.config.discord_webhook_env, "").strip()
        if webhook:
            for deal in deal_list:
                self._send_discord(webhook, deal)
                sent += 1
        else:
            logger.warning(
                "Discord webhook env %s is not set; skipping Discord alerts",
                self.config.discord_webhook_env,
            )

        if self.config.email.enabled:
            self._send_email_batch(deal_list)

        return sent

    def _send_discord(self, webhook_url: str, deal: DealCandidate) -> None:
        embed = _build_discord_embed(deal)
        payload = {"embeds": [embed], "username": "Flight Deal Bot"}

        if self.dry_run:
            logger.info("DRY RUN Discord embed: %s", payload)
            return

        with httpx.Client(timeout=30.0) as client:
            response = client.post(webhook_url, json=payload)
            response.raise_for_status()

    def _send_email_batch(self, deals: list[DealCandidate]) -> None:
        cfg = self.config.email
        host = os.environ.get(cfg.smtp_host_env, "")
        port = int(os.environ.get(cfg.smtp_port_env, "587"))
        user = os.environ.get(cfg.smtp_user_env, "")
        password = os.environ.get(cfg.smtp_password_env, "")
        to_addr = os.environ.get(cfg.alert_to_env, "")
        from_addr = os.environ.get(cfg.from_env, user)

        if not all([host, user, password, to_addr]):
            logger.warning("Email enabled but SMTP secrets incomplete; skipping email")
            return

        lines = []
        for deal in deals:
            o = deal.offer
            savings = (
                f"{deal.savings_percent:.0f}% vs typical"
                if deal.savings_percent is not None
                else "savings n/a"
            )
            lines.append(
                f"{o.origin}→{o.destination} {o.depart_date}–{o.return_date}: "
                f"${o.price_usd:.0f} ({savings}) {o.airline} · {o.stops} stop(s)\n"
                f"{o.booking_link or '(no link)'}\n"
            )

        msg = EmailMessage()
        msg["Subject"] = f"✈ {len(deals)} flight deal(s) found"
        msg["From"] = from_addr
        msg["To"] = to_addr
        msg.set_content("\n".join(lines))

        if self.dry_run:
            logger.info("DRY RUN email to %s:\n%s", to_addr, msg.as_string())
            return

        with smtplib.SMTP(host, port) as smtp:
            smtp.starttls()
            smtp.login(user, password)
            smtp.send_message(msg)


def _build_discord_embed(deal: DealCandidate) -> dict:
    o = deal.offer
    title = f"{o.origin} → {o.destination} · ${o.price_usd:.0f}"

    if deal.baseline_price is not None and deal.savings_percent is not None:
        typical = f"${deal.baseline_price:.0f} typical (60d median)"
        savings = f"**{deal.savings_percent:.0f}% below baseline**"
    else:
        typical = "Building baseline — need more price history"
        savings = "Baseline not ready yet"

    stops_label = "Nonstop" if o.stops == 0 else f"{o.stops} stop(s)"

    reasons = []
    for reason in deal.reasons:
        if reason == "below_baseline" and deal.savings_percent is not None:
            reasons.append(f"≥{deal.savings_percent:.0f}% under 60d median")
        elif reason == "steal_threshold":
            reasons.append("Steal threshold")
        elif reason == "api_price_insight":
            reasons.append("API: low price")
        else:
            reasons.append(reason)

    fields = [
        {"name": "Dates", "value": f"{o.depart_date} → {o.return_date}", "inline": True},
        {"name": "Airline", "value": o.airline, "inline": True},
        {"name": "Stops / layover", "value": f"{stops_label}, max {o.max_layover_hours:.1f}h", "inline": True},
        {"name": "Region", "value": deal.region, "inline": True},
        {"name": "Typical", "value": typical, "inline": False},
        {"name": "Why flagged", "value": ", ".join(reasons) or savings, "inline": False},
    ]

    embed: dict = {
        "title": title,
        "description": savings,
        "color": DISCORD_GOLD if deal.savings_percent and deal.savings_percent >= 40 else DISCORD_GREEN,
        "fields": fields,
        "footer": {"text": "Flight Deal Alert · prices change quickly"},
    }

    if o.booking_link:
        embed["url"] = o.booking_link

    return embed