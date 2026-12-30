"""SQLite by default. Set TEST_DATABASE_URL to run on Postgres: the tests empty the `storefront` schema.

Inventory is a small fake that keeps the real rule: a sale never takes more units than there are.
All people, businesses and numbers here are made up.
"""
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

_db = Path(tempfile.mkdtemp(prefix="dsd-storefront-")) / "test.db"
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL") or f"sqlite+aiosqlite:///{_db.as_posix()}"
os.environ["AZURE_OPENAI_API_KEY"] = ""
os.environ["B2B_AGENT_URL"] = ""  # the fixed schedule, unless a test brings an agent (D69)

import httpx  # noqa: E402
import pytest  # noqa: E402

from app import main, stock  # noqa: E402
from app.models import SCHEMA, Base, engine  # noqa: E402
from dsd_common.db import create_tables  # noqa: E402
from dsd_contracts import SIM_EPOCH  # noqa: E402

DAY, HOUR = 3, 14
NOON = datetime(2026, 12, 29, 6, 30, tzinfo=UTC)  # 12:00 in India
MORNING = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)  # 05:30
NIGHT = datetime(2026, 12, 29, 17, 0, tzinfo=UTC)  # 22:30


def batch(batch_id="B-MILK-003", sku="MILK-1L", name="Toned milk 1 L", category="dairy", units=40, price=60.0,
          list_price=60.0, unit_cost=38.0, floor=30.0, hours=8.0, status="active"):
    return {"batch_id": batch_id, "sku": sku, "name": name, "category": category, "units": units,
            "unit_cost": unit_cost, "list_price": list_price, "price": price, "floor_price": floor,
            "expires_at": (SIM_EPOCH + timedelta(days=DAY - 1, hours=HOUR + hours)).isoformat(),
            "hours_to_expiry": hours, "status": status}


class FakeInventory:
    def __init__(self):
        self.batches = [
            batch(),
            batch("B-JAM-001", "JAM-250", "Mixed fruit jam 250 g", "pantry", 50, 110, 110, 72, 60, 480),
            batch("B-BREAD-003", "BREAD-WHT", "White bread 400 g", "bakery", 0, 45, 45, 28, 20, 7, "sold_out"),
        ]
        self.sales: dict[str, dict] = {}
        self.is_down = False
        self.before_sale = lambda: None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        import json
        if self.is_down:
            raise httpx.ConnectError("down")
        if request.url.path == "/batches":
            return httpx.Response(200, json=self.batches)
        if request.url.path == "/stock/popular":
            return httpx.Response(200, json=[{"sku": "JAM-250", "units": 9}, {"sku": "BREAD-WHT", "units": 5}])
        sale, key = json.loads(request.content), request.headers["Idempotency-Key"]
        self.before_sale()
        if key in self.sales:
            return httpx.Response(201, json={"ok": True})
        b = next(b for b in self.batches if b["batch_id"] == sale["batch_id"])
        if b["units"] < sale["units"]:
            return httpx.Response(409, json={"detail": "short"})
        b["units"] -= sale["units"]
        self.sales[key] = sale
        return httpx.Response(201, json={"ok": True})

    def units(self, batch_id):
        return next(b["units"] for b in self.batches if b["batch_id"] == batch_id)


@pytest.fixture
def inventory(monkeypatch):
    fake = FakeInventory()
    monkeypatch.setattr(stock, "client", httpx.AsyncClient(transport=httpx.MockTransport(fake), base_url="http://inventory"))
    return fake


@pytest.fixture
def clock():
    """The real time, which decides whether businesses may order."""
    state = {"now": NOON}
    main.app.dependency_overrides[main.wall_clock] = lambda: state["now"]
    yield lambda now: state.update(now=now)
    main.app.dependency_overrides.clear()


@pytest.fixture
async def api(inventory, clock):
    await create_tables(engine, Base.metadata, schema=SCHEMA)
    async with engine.begin() as conn:
        for t in reversed(Base.metadata.sorted_tables):
            await conn.execute(t.delete())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(main.app), base_url="http://storefront") as c:
        yield c
    await engine.dispose()


def user(name, role):
    return {"X-User-Id": f"id-{name}", "X-User-Email": f"{name}@example.com", "X-User-Role": role}


ASHA, RAVI = user("asha", "customer"), user("ravi", "customer")
CAFE, SHOP = user("cafe", "business"), user("shop", "business")
BOSS, CLERK = user("boss", "manager"), user("clerk", "viewer")
