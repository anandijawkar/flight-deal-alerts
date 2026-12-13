"""SQLite / Postgres-compatible persistence for price checks and alerts."""

from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Generator, Iterable

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    create_engine,
    func,
    select,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from fetcher import FlightOffer


class Base(DeclarativeBase):
    pass


class PriceCheck(Base):
    __tablename__ = "price_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    origin: Mapped[str] = mapped_column(String(3), index=True)
    destination: Mapped[str] = mapped_column(String(3), index=True)
    depart_date: Mapped[date] = mapped_column(Date)
    return_date: Mapped[date] = mapped_column(Date)
    price_usd: Mapped[float] = mapped_column(Float)
    airline: Mapped[str] = mapped_column(String(128))
    stops: Mapped[int] = mapped_column(Integer)
    max_layover_hours: Mapped[float] = mapped_column(Float)
    booking_link: Mapped[str] = mapped_column(String(2048), default="")
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    __table_args__ = (
        Index("ix_route_dates_checked", "origin", "destination", "depart_date", "return_date"),
    )


class SentAlert(Base):
    __tablename__ = "sent_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alert_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    origin: Mapped[str] = mapped_column(String(3))
    destination: Mapped[str] = mapped_column(String(3))
    depart_date: Mapped[date] = mapped_column(Date)
    return_date: Mapped[date] = mapped_column(Date)
    price_usd: Mapped[float] = mapped_column(Float)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def build_alert_hash(offer: FlightOffer) -> str:
    """Stable id for a fare so duplicate alerts are suppressed."""
    bucketed_price = int(round(offer.price_usd / 5.0) * 5)
    raw = "|".join(
        [
            offer.origin,
            offer.destination,
            offer.depart_date.isoformat(),
            offer.return_date.isoformat(),
            str(bucketed_price),
            offer.airline.strip().lower(),
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class FlightDatabase:
    def __init__(self, database_url: str) -> None:
        connect_args: dict[str, object] = {}
        if database_url.startswith("sqlite"):
            connect_args["check_same_thread"] = False
        self.engine = create_engine(database_url, future=True, connect_args=connect_args)
        self._session_factory = sessionmaker(
            bind=self.engine, autoflush=False, autocommit=False, expire_on_commit=False
        )

    @classmethod
    def from_config(cls, sqlite_path: str) -> "FlightDatabase":
        url = os.environ.get("DATABASE_URL")
        if not url:
            path = sqlite_path.replace("\\", "/")
            if not path.startswith("/") and not (len(path) > 1 and path[1] == ":"):
                os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            url = f"sqlite:///{path}"
        return cls(url)

    def init_schema(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Generator[Session, None, None]:
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def record_offers(self, offers: Iterable[FlightOffer], checked_at: datetime | None = None) -> int:
        ts = checked_at or datetime.now(timezone.utc)
        rows = 0
        with self.session() as session:
            for offer in offers:
                session.add(
                    PriceCheck(
                        origin=offer.origin,
                        destination=offer.destination,
                        depart_date=offer.depart_date,
                        return_date=offer.return_date,
                        price_usd=offer.price_usd,
                        airline=offer.airline,
                        stops=offer.stops,
                        max_layover_hours=offer.max_layover_hours,
                        booking_link=offer.booking_link,
                        checked_at=ts,
                    )
                )
                rows += 1
        return rows

    def rolling_median_price(
        self,
        origin: str,
        destination: str,
        *,
        rolling_days: int,
        as_of: datetime | None = None,
    ) -> float | None:
        as_of = as_of or datetime.now(timezone.utc)
        cutoff = as_of.timestamp() - rolling_days * 86400
        cutoff_dt = datetime.fromtimestamp(cutoff, tz=timezone.utc)

        with self.session() as session:
            stmt = (
                select(PriceCheck.price_usd)
                .where(
                    PriceCheck.origin == origin.upper(),
                    PriceCheck.destination == destination.upper(),
                    PriceCheck.checked_at >= cutoff_dt,
                )
                .order_by(PriceCheck.price_usd)
            )
            prices = [float(row[0]) for row in session.execute(stmt).all()]

        if not prices:
            return None
        mid = len(prices) // 2
        if len(prices) % 2 == 1:
            return prices[mid]
        return (prices[mid - 1] + prices[mid]) / 2.0

    def has_sent_alert(self, alert_hash: str) -> bool:
        with self.session() as session:
            exists = session.execute(
                select(func.count()).select_from(SentAlert).where(SentAlert.alert_hash == alert_hash)
            ).scalar_one()
            return int(exists) > 0

    def mark_alert_sent(self, offer: FlightOffer, alert_hash: str) -> None:
        with self.session() as session:
            session.add(
                SentAlert(
                    alert_hash=alert_hash,
                    origin=offer.origin,
                    destination=offer.destination,
                    depart_date=offer.depart_date,
                    return_date=offer.return_date,
                    price_usd=offer.price_usd,
                    sent_at=datetime.now(timezone.utc),
                )
            )