"""The one low-price extra a basket may get: food close to its date that suits what is already in it.

Code picks it and prices it. The browser shows the answer, and the order works it out again.
"""
import math
from dataclasses import dataclass

from .settings import settings
from .stock import Item, Shelf

MIN_SAVING = 0.10  # a smaller cut is not worth asking about

_PAIRS = {
    "BREAD-WHT": "BUTTER-100 JAM-250 EGGS-6 CHEESE-200 TOMATO-500",
    "BUN-4": "CHICKEN-500 CHEESE-200 SALAD-200 TOMATO-500 PANEER-200",
    "MILK-1L": "OATS-500 COCOA-100 BANANA-6 CAKE-300 BREAD-WHT",
    "CURD-400": "BERRIES-200 BANANA-6 OATS-500 CHICKEN-500",
    "EGGS-6": "BUTTER-100 SPINACH-250 CHEESE-200 TOMATO-500",
    "PASTA-500": "TOMATO-500 CHEESE-200 CHICKEN-500 SPINACH-250 PANEER-200",
    "PANEER-200": "SPINACH-250 TOMATO-500",
    "OATS-500": "BANANA-6 BERRIES-200",
    "CAKE-300": "BERRIES-200 COCOA-100",
    "FISH-400": "SALAD-200 TOMATO-500 SPINACH-250",
    "CHICKEN-500": "SALAD-200 TOMATO-500 SPINACH-250",
}
GOES_WITH = frozenset(frozenset((sku, other)) for sku, others in _PAIRS.items() for other in others.split())


@dataclass(frozen=True)
class AddOn:
    item: Item
    price: float
    goes_with: str  # the name of a product in the basket


def price_for(item: Item) -> float | None:
    """Whole rupees, never below the item's minimum. None when that leaves too little to save."""
    price = float(math.ceil(round(max(item.price * (1 - settings.add_on_discount), item.lowest_unit_price), 6)))
    return price if price <= item.price * (1 - MIN_SAVING) else None


def pick(shelf: Shelf, basket: dict[str, int], prefer: str | None = None) -> AddOn | None:
    """The best extra for this basket (sku -> units), or `prefer` while it still qualifies."""
    inside = [shelf.items[sku] for sku in basket if sku in shelf.items]
    worth = sum(item.price * basket[item.sku] for item in inside)
    found = []
    for item in shelf.items.values():
        partners = [other for other in inside if frozenset((item.sku, other.sku)) in GOES_WITH]
        if (item.sku in basket or item.units < 1 or not partners
                or not 0 < item.hours_left <= settings.add_on_within_hours
                or item.price > worth):  # a cheap product must not unlock a dear one
            continue
        price = price_for(item)
        if price is not None:
            rank = (item.sku != prefer, -len(partners), item.hours_left, price / item.price, item.sku)
            found.append((rank, AddOn(item, price, partners[0].name)))
    return min(found, key=lambda f: f[0])[1] if found else None
