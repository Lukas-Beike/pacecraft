"""Fresh SQLCipher runtime for local integration tests; all providers are blocked."""

import os
import sys
from dataclasses import replace
from datetime import UTC, date, timedelta

FIXTURE_DEMO_SEED_VERSION = "10"

# This file is mounted only in disposable test containers, never normal startup.
# The published fixture password is only acceptable in a container that explicitly
# declares itself disposable; the guard runs before any environment or server state.
DISPOSABLE_FIXTURE_MARKER = "AI_COACH_DISPOSABLE_FIXTURE"


def require_disposable_fixture_marker() -> None:
    """Refuse to start the fixture unless the disposable-container marker is exactly 1."""
    if os.environ.get(DISPOSABLE_FIXTURE_MARKER) != "1":
        raise SystemExit(
            f"Refusing to start the browser fixture: {DISPOSABLE_FIXTURE_MARKER}=1 "
            "is required and is set only by disposable fixture containers."
        )


if __name__ == "__main__":
    require_disposable_fixture_marker()
# The container paths are the defaults; a host without Docker names its own (docs/testing.md).
FIXTURE_DATA_DIR = os.path.normpath(
    os.environ.get("FIXTURE_DATA_DIR") or "/data/coach-fixture-data"
)
FIXTURE_APP_DIR = os.environ.get("FIXTURE_APP_DIR") or "/app"
if os.path.basename(FIXTURE_DATA_DIR) != "coach-fixture-data":
    raise SystemExit(
        "FIXTURE_DATA_DIR must name a directory called coach-fixture-data: the fixture never uses another data directory."
    )
os.environ.update(
    {
        "DATA_DIR": FIXTURE_DATA_DIR,
        "APP_PASSWORD": "e2e-fixture-password-1234",
        "INTERVALS_API_KEY": "",
        "GARMIN_EMAIL": "",
        "GARMIN_PASSWORD": "",
        "GARMINTOKENS": os.path.join(
            os.path.dirname(FIXTURE_DATA_DIR), "fixture-no-tokens"
        ),
        "GARMIN_FIXTURE_PATH": "",
        "COOKIE_SECURE": "false",
    }
)
sys.path.insert(0, FIXTURE_APP_DIR)
import server
from backend.errors import AppError
from backend.http_api import auth as http_auth
from backend.providers import http as provider_http
from backend.sync.garmin_snapshot_writer import GarminSnapshotWriter

FIXTURE_SOURCE = "synthetic fixture"


def pin_athlete_day() -> None:
    """`run_browser_tests.py --today` (#3200): the athlete clock shows that date at
    the real time of day, so a weekday-dependent spec fails on the pinned day. The
    one clock instance is shared by every service, so its time source is replaced."""
    pinned = os.environ.get("FIXTURE_TODAY")
    if not pinned:
        return
    day = date.fromisoformat(pinned)
    real = server.ATHLETE_CLOCK._now

    def now(zone=None):
        return real(zone).replace(year=day.year, month=day.month, day=day.day)

    server.ATHLETE_CLOCK._now = now


pin_athlete_day()


def blocked_provider(*args, **kwargs):
    raise AppError(
        503, "Synthetic provider unavailable", reason="fixture_provider_unavailable"
    )


provider_http.JsonHttpClient.request = blocked_provider


# Browser scenarios deliberately poll and reload the single disposable fixture
# far more aggressively than one athlete does. Rate limiting has dedicated unit
# coverage; disable it here to keep unrelated UI scenarios order-independent.
http_auth.RATE_LIMITER.allow = lambda key, limit, window_seconds: (True, 0)


initialise = server.initialise_database


def initialise_fixture():
    initialise()
    # Opt-in standard data for the demo container. The demo seed is versioned,
    # so restarts leave the data as-is.
    if os.environ.get("FIXTURE_AUTO_SEED") == "1":
        seed_preview_demo()


def _fixture_demo_garmin(today):
    """Return a provider-shaped Garmin payload with dated and sparse body and energy values."""
    daily_stats = []
    weight = []
    for offset in range(90):
        day = today - timedelta(days=offset)
        daily_stats.append(
            {
                "calendarDate": day.isoformat(),
                "activeKilocalories": 0 if offset == 12 else 420 + (offset % 6) * 35,
                "bmrKilocalories": 0 if offset == 12 else 1540 + (offset % 4) * 8,
                "totalKilocalories": 0 if offset == 12 else 1960 + (offset % 6) * 42,
                "totalSteps": 6500 + (offset % 5) * 900,
                "floorsAscended": 5 + offset % 7,
            }
        )
        # Weight is measured every other day; body fat is intentionally sparse.
        if offset % 2 != 1:
            row = {
                "calendarDate": day.isoformat(),
                "weightKg": round(
                    73.8 - (89 - min(offset, 89)) * 0.02 + (offset % 4) * 0.1, 2
                ),
            }
            if offset % 10 == 0:
                row.update(
                    {
                        "bodyFat": round(17.4 - (89 - min(offset, 89)) * 0.02, 1),
                        "bodyFatUnit": "percent",
                    }
                )
            weight.append(row)
    return {
        "source": FIXTURE_SOURCE,
        "synced_at": server.runtime_clock.utc_now(),
        "provider_sync": {
            "read_window": {
                "start": (today - timedelta(days=89)).isoformat(),
                "end": today.isoformat(),
            }
        },
        "source_freshness": {
            source: {
                "freshness": "current",
                "fetched_at": server.runtime_clock.utc_now(),
                "observed_at": today.isoformat(),
            }
            for source in ("daily_stats", "weight")
        },
        "weight": weight,
        "daily_stats": daily_stats,
    }


def _save_garmin_snapshot(db, payload):
    """Store a fixture Garmin payload through the Garmin writer."""
    GarminSnapshotWriter(server.KEY_VALUE_REPOSITORY, lambda: UTC).write(db, payload)


def _fixture_nutrition_products():
    """Local manual products show gram/ml bases and archived catalog entries."""
    service = server.NUTRITION_SERVICES.meal_library_service()
    existing = {
        item["id"]
        for item in service.product_catalog.list_products(include_archived=True)
    }
    for key, name, unit, kcal, carbs, protein, fat, status in (
        ("oats", "Synthetic oats", "g", 370, 60, 13, 7, "active"),
        ("drink", "Synthetic sports drink", "ml", 24, 6, 0, 0, "active"),
        ("gel", "Synthetic archived gel", "g", 250, 62, 0, 0, "archived"),
    ):
        product_id = f"fixture-product-{key}"
        if product_id not in existing:
            service.product_catalog.save_product(
                {
                    "id": product_id,
                    "name": name,
                    "basis_amount": 100,
                    "basis_unit": unit,
                    "kcal": kcal,
                    "carbs_g": carbs,
                    "protein_g": protein,
                    "fat_g": fat,
                    "source": "manual",
                    "status": status,
                }
            )


def seed_preview_demo():
    """Populate only the disposable preview with fake data across the kept areas."""
    with server.database_manager().unit_of_work() as db:
        version = server.KEY_VALUE_REPOSITORY.get(db, "preview_demo_seed_version")
        if version == FIXTURE_DEMO_SEED_VERSION:
            return {"ready": True}
    today = server.ATHLETE_CLOCK.now().date()
    server.ATHLETE_DATA.profile().save(
        {
            **server.ATHLETE_DATA.profile().get(),
            "name": "Demo-Athlet",
            "goals": "Gewicht halten und gleichmäßig essen.",
            "weight_kg": 72,
            "height_cm": 180,
            "sleep_target_hours": 8,
        }
    )
    _fixture_nutrition_products()
    server.NUTRITION_SERVICES.meal_library_service().save_template(
        {
            "name": "Demo-Porridge",
            "description": "Haferflocken, Banane und Joghurt",
            "kcal": 520,
            "carbs_g": 78,
            "protein_g": 22,
            "fat_g": 12,
            "source": "manual",
        }
    )
    for offset in range(7):
        for description, kcal, carbs, protein, fat in [
            ("Porridge mit Banane", 520, 78, 22, 12),
            ("Reis mit Gemüse und Tofu", 720, 95, 32, 22),
            ("Pasta mit Tomatensauce", 650, 90, 25, 18),
        ]:
            server.NUTRITION_SERVICES.diary_service().log_meal(
                {
                    "meal_date": (today - timedelta(days=offset)).isoformat(),
                    "description": description,
                    "kcal": kcal,
                    "carbs_g": carbs,
                    "protein_g": protein,
                    "fat_g": fat,
                    "source": "manual",
                }
            )
    with server.database_manager().unit_of_work() as db:
        _save_garmin_snapshot(db, _fixture_demo_garmin(today))
        server.KEY_VALUE_REPOSITORY.set(
            db, "preview_demo_seed_version", FIXTURE_DEMO_SEED_VERSION
        )
    return {"ready": True}


class FixtureHandler(server.HTTP_API.request_handler_class()):
    def do_GET(self):
        if self.path == "/api/fixture/demo":
            try:
                self.auth_service.require_auth(self)
                self.send_json(200, seed_preview_demo())
            except AppError as error:
                self.send_json(error.status, {"error": error.message})
            return
        super().do_GET()


server.initialise_database = initialise_fixture
server.HTTP_API = replace(server.HTTP_API, request_handler_class=lambda: FixtureHandler)
if __name__ == "__main__":
    server.main()
