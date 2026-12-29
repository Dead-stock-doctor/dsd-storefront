import uuid

import pytest

from app import addon, stock
from app.settings import settings
from dsd_contracts import api as A

from .conftest import ASHA, CAFE, batch

PASTA = batch("B-PASTA-001", "PASTA-500", "Pasta 500 g", "pantry", 50, 85, 85, 55, 45, 480)
TOMATO = batch("B-TOMATO-003", "TOMATO-500", "Tomatoes 500 g", "produce", 20, 40, 40, 22, 16, 20)
CHEESE = batch("B-CHEESE-003", "CHEESE-200", "Cheese slices 200 g", "dairy", 9, 140, 140, 98, 80, 10)


def shelf(*batches):
    return stock.shelf_of([A.BatchRecord.model_validate(b) for b in batches])


def picked(basket, *batches, prefer=None):
    extra = addon.pick(shelf(*batches), basket, prefer)
    return extra and (extra.item.sku, extra.price)


def test_it_suits_the_basket_and_is_close_to_its_date():
    assert picked({"PASTA-500": 1}, PASTA, TOMATO) == ("TOMATO-500", 30)
    assert picked({"PASTA-500": 1}, PASTA, TOMATO | {"hours_to_expiry": 30}) is None
    assert picked({"PASTA-500": 1}, PASTA, batch()) is None  # milk does not go with pasta
    assert picked({"PASTA-500": 1, "TOMATO-500": 1}, PASTA, TOMATO) is None  # already in it
    assert picked({"PASTA-500": 1}, PASTA, TOMATO | {"units": 0, "status": "sold_out"}) is None
    assert picked({"GONE": 1}, PASTA, TOMATO) is None


def test_the_soonest_to_expire_wins_unless_one_was_already_taken():
    assert picked({"PASTA-500": 2}, PASTA, TOMATO, CHEESE) == ("CHEESE-200", 105)
    assert picked({"PASTA-500": 2}, PASTA, TOMATO, CHEESE, prefer="TOMATO-500") == ("TOMATO-500", 30)
    assert picked({"PASTA-500": 1}, PASTA, TOMATO, CHEESE, prefer="CHEESE-200") == ("TOMATO-500", 30)  # too dear for it


@pytest.mark.parametrize("hours", [3, 6, 7, 20])
@pytest.mark.parametrize("cut", [0, 0.25, 0.9])
def test_the_price_never_goes_below_the_minimum(monkeypatch, hours, cut):
    monkeypatch.setattr(settings, "add_on_discount", cut)
    for price in range(16, 41):
        found = picked({"PASTA-500": 1}, PASTA, TOMATO | {"price": price, "hours_to_expiry": hours})
        if found:
            assert (16 if hours <= 6 else 22) <= found[1] <= 0.9 * price


async def ask(api, *lines, who=ASHA, **more):
    return await api.post("/shop/add-on", json={"lines": [{"sku": s, "units": n} for s, n in lines]} | more, headers=who)


def order(add_on, *lines):
    return {"id": str(uuid.uuid4()), "add_on": add_on, "lines": [{"sku": s, "units": n, "price": p} for s, n, p in lines]}


@pytest.fixture
def pantry(inventory):
    inventory.batches += [PASTA | {}, TOMATO | {}, CHEESE | {}]
    return inventory


async def test_the_offer_is_bought_once_at_its_price(api, pantry):
    offer = (await ask(api, ("PASTA-500", 1))).json()
    assert offer == {"sku": "TOMATO-500", "name": "Tomatoes 500 g", "category": "produce", "price": 30,
                     "usual_price": 40, "goes_with": "Pasta 500 g"}
    body = order({"sku": "TOMATO-500", "price": 30}, ("PASTA-500", 1, 85))
    first = await api.post("/shop/orders", json=body, headers=ASHA)
    again = await api.post("/shop/orders", json=body, headers=ASHA)
    assert first.status_code == 201 and first.json()["total"] == 115 and first.json() == again.json()
    assert pantry.units("B-TOMATO-003") == 19


@pytest.mark.parametrize("add_on,lines", [
    ({"sku": "TOMATO-500", "price": 1}, [("PASTA-500", 1, 85)]),  # a price of their own
    ({"sku": "CHEESE-200", "price": 105}, [("PASTA-500", 1, 85)]),  # dearer than the basket
    ({"sku": "JAM-250", "price": 83}, [("PASTA-500", 1, 85)]),  # not close to its date
    ({"sku": "TOMATO-500", "price": 30}, [("TOMATO-500", 1, 40), ("PASTA-500", 1, 85)]),  # a cheap second one
    ({"sku": "NOPE", "price": 1}, [("PASTA-500", 1, 85)]),
])
async def test_an_extra_that_was_not_offered_buys_nothing(api, pantry, add_on, lines):
    r = await api.post("/shop/orders", json=order(add_on, *lines), headers=ASHA)
    assert r.status_code == 409 and not pantry.sales


async def test_who_may_ask_and_what(api, pantry):
    assert (await ask(api, ("PASTA-500", 1), who=CAFE)).status_code == 403
    assert (await ask(api)).status_code == 422
    assert (await ask(api, ("PASTA-500", 0))).status_code == 422
    assert (await ask(api, ("JAM-250", 1))).json() is None
