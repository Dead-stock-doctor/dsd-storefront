"""What is on the shelf, from inventory. The only module that talks to it."""
import logging
import math
from dataclasses import dataclass

import httpx
from pydantic import TypeAdapter

from dsd_contracts import SIM_EPOCH
from dsd_contracts import api as A

from .settings import settings

log = logging.getLogger("storefront.stock")
_BATCHES = TypeAdapter(list[A.BatchRecord])
client = httpx.AsyncClient(base_url=settings.inventory_url, timeout=10)

PACKS = {"MILK-1L": 12, "CURD-400": 12, "SALAD-200": 6, "CHEESE-200": 6, "BERRIES-200": 6, "CHICKEN-500": 5,
         "FISH-400": 5, "CAKE-300": 5, "OATS-500": 6, "COCOA-100": 6, "JAM-250": 6}
USUAL_PACK = 10


class Unavailable(Exception):
    """Inventory did not answer."""


@dataclass(frozen=True)
class Item:
    """One product at the lowest price it has today. Units of a dearer batch join once the cheaper ones are gone, so
    the price on the page is the price of every unit it offers."""
    sku: str
    name: str
    category: str
    price: float
    list_price: float
    units: int
    hours_left: float
    batches: tuple[tuple[str, int], ...]  # (batch, units), the soonest to expire first
    lowest_unit_price: float

    @property
    def pack_size(self) -> int:
        return PACKS.get(self.sku, USUAL_PACK)

    @property
    def packs(self) -> int:
        return self.units // self.pack_size

    @property
    def pack_price(self) -> float:
        """Whole rupees, below the price of single units and never below the store's limit."""
        unit = max(self.price * (1 - settings.bulk_discount), self.lowest_unit_price)
        return float(min(math.ceil(round(unit * self.pack_size, 6)), round(self.price * self.pack_size, 2)))

    def take(self, units: int) -> list[tuple[str, int]]:
        """Which batches the units come from. The caller has checked that there are enough."""
        out = []
        for batch_id, there in self.batches:
            if units <= 0:
                break
            out.append((batch_id, min(units, there)))
            units -= there
        return out


@dataclass(frozen=True)
class Shelf:
    day: int
    hour: int
    items: dict[str, Item]


def lowest(b: A.BatchRecord) -> float:
    """The orchestrator's rule: below cost only in a batch's last hours, and never below its floor."""
    floor = b.floor_price if b.hours_to_expiry <= settings.below_cost_within_hours else max(b.floor_price, b.unit_cost)
    return min(floor, b.price)


def shelf_of(records: list[A.BatchRecord]) -> Shelf:
    if not records:
        raise Unavailable("nothing has been delivered yet")
    hours = round((records[0].expires_at - SIM_EPOCH).total_seconds() / 3600 - records[0].hours_to_expiry)
    items = {}
    for sku in dict.fromkeys(b.sku for b in records):
        mine = [b for b in records if b.sku == sku]
        live = [b for b in mine if b.status == "active"]
        price = min((b.price for b in live), default=mine[-1].list_price)
        group = sorted((b for b in live if b.price == price), key=lambda b: b.hours_to_expiry)
        items[sku] = Item(
            sku=sku, name=mine[-1].name, category=mine[-1].category, price=price, list_price=mine[-1].list_price,
            units=sum(b.units for b in group), hours_left=group[0].hours_to_expiry if group else 0,
            batches=tuple((b.batch_id, b.units) for b in group),
            lowest_unit_price=max((lowest(b) for b in group), default=price))
    return Shelf(hours // 24 + 1, hours % 24, items)


async def _request(method: str, url: str, **kw) -> httpx.Response:
    try:
        r = await client.request(method, url, **kw)
    except httpx.TransportError as e:
        raise Unavailable(type(e).__name__) from e
    if r.status_code >= 500:
        raise Unavailable(f"inventory answered {r.status_code}")
    return r


async def shelf() -> Shelf:
    r = await _request("GET", "/batches")
    r.raise_for_status()
    return shelf_of(_BATCHES.validate_json(r.content))


async def popular() -> list[str]:
    """Best sellers of the last week. The shop still opens without them."""
    try:
        r = await _request("GET", "/stock/popular")
        r.raise_for_status()
        return [row["sku"] for row in r.json()]
    except (Unavailable, httpx.HTTPError) as e:
        log.warning("no best sellers: %r", e)
        return []


async def sell(batch_id: str, units: int, price: float, channel: str, day: int, hour: int, key: str) -> bool:
    """False when somebody else took the units first. Safe to repeat with the same key."""
    sale = A.SaleIn(batch_id=batch_id, units=units, price=price, channel=channel, sim_day=day, sim_hour=hour)
    r = await _request("POST", "/sales", json=sale.model_dump(), headers={"Idempotency-Key": key})
    if r.status_code in (404, 409):
        return False
    r.raise_for_status()
    return True
