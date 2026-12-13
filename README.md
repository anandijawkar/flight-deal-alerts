# Flight Deal Alerts

Lightweight, in-house flight deal watcher (Going / Scott's Cheap Flights style). It checks configured routes on a schedule, stores price history in SQLite or Postgres, detects fare drops against a rolling baseline, and sends Discord (and optional email) alerts without duplicates.

## Quick start (mock mode)

No API keys required for a first run:

```bash
python -m venv .venv
.venv\Scripts\activate   # Windows
pip install -r requirements.txt
python main.py --dry-run --max-pairs 1
```

`--dry-run` forces mock flight data (`MOCK_FLIGHTS=1` behavior) and logs Discord payloads instead of posting when `DISCORD_WEBHOOK_URL` is unset.

## Configuration

Edit [`config.yaml`](config.yaml):

- **origins** — home airport IATA codes
- **destinations** — regions, airport lists, `max_budget_usd`, `steal_threshold_usd`
- **search_window** — months out and trip lengths to scan
- **filters** — cabin class, max stops, max layover hours
- **deals** — 60-day median baseline, minimum % discount, API price insights

Secrets live in environment variables (see [`.env.example`](.env.example)), not in the repo.

## Production run

```bash
set RAPIDAPI_KEY=your_key
set RAPIDAPI_HOST=your-rapidapi-host
set DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
python main.py
```

Swap in your exact RapidAPI Google Flights host and path via `RAPIDAPI_HOST` and `RAPIDAPI_FLIGHTS_PATH`. [`fetcher.py`](fetcher.py) parses common response shapes; adjust `_parse_offers` if your provider’s JSON differs.

### Postgres

Set `DATABASE_URL` (SQLAlchemy URL). The GitHub Action skips committing SQLite when this is set.

## Deal logic

For each origin–destination and date pair, the cheapest itinerary that passes filters is evaluated:

1. **Baseline** — median price over the last 60 days (per route, all stored checks)
2. **Deal** — current fare is ≥35% below baseline, **or** at/below the region `steal_threshold_usd`, **or** API `price_insight` is `low`
3. **Deduping** — `alert_hash` in SQLite/Postgres prevents repeat alerts for the same fare bucket

## GitHub Actions

[`.github/workflows/flight_checker.yml`](.github/workflows/flight_checker.yml) runs every 12 hours (and on manual dispatch).

Repository secrets:

| Secret | Required |
|--------|----------|
| `RAPIDAPI_KEY` | Yes (unless you set `MOCK_FLIGHTS: 1` in the workflow for testing) |
| `RAPIDAPI_HOST` | Yes |
| `DISCORD_WEBHOOK_URL` | Recommended |
| `DATABASE_URL` | Optional (Postgres); omit to persist `data/flight_deals.db` in the repo |

## Project layout

| File | Role |
|------|------|
| `config.yaml` | Routes, budgets, filters, deal rules |
| `config_loader.py` | Typed config loading |
| `fetcher.py` | RapidAPI client + mock mode |
| `db.py` | Price history and alert dedupe |
| `analyzer.py` | Baseline and deal detection |
| `notifier.py` | Discord embeds and email |
| `main.py` | CLI entrypoint |

## License

Private / personal use — customize as needed.