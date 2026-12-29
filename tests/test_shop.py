import uuid

import pytest

from .conftest import ASHA, BOSS, CAFE, CLERK, RAVI


def order(*lines, id_=None):
    return {"id": id_ or str(uuid.uuid4()), "lines": [{"sku": s, "units": n, "price": p} for s, n, p in lines]}


async def test_the_shop_shows_prices_picks_and_what_is_left_but_no_costs(api):
    items = {i["sku"]: i for i in (await api.get("/shop/catalogue", headers=ASHA)).json()}
    assert items["MILK-1L"]["units"] == 40 and items["MILK-1L"]["is_last_day"]
    assert items["JAM-250"]["is_top_pick"] and not items["JAM-250"]["is_last_day"]
    assert items["BREAD-WHT"]["units"] == 0 and not items["BREAD-WHT"]["is_top_pick"]
    assert not {"unit_cost", "floor_price", "lowest_unit_price"} & set(items["MILK-1L"])


async def test_an_order_takes_the_units_once_however_often_it_is_sent(api, inventory):
    body = order(("MILK-1L", 3, 60), ("JAM-250", 1, 110))
    first = await api.post("/shop/orders", json=body, headers=ASHA)
    again = await api.post("/shop/orders", json=body, headers=ASHA)
    assert first.status_code == 201 and first.json()["total"] == 290 and first.json() == again.json()
    assert inventory.units("B-MILK-003") == 37 and len(inventory.sales) == 2
    key, sale = next(iter(inventory.sales.items()))
    assert sale["channel"] == "shelf" and int(key.rsplit(":", 1)[1]) == 2 * 24 + 14  # learning reads the hour here


@pytest.mark.parametrize("lines,why", [
    ([("MILK-1L", 41, 60)], "Only 40"), ([("MILK-1L", 1, 48)], "now ₹60"), ([("BREAD-WHT", 1, 45)], "Only 0"),
    ([("NOPE", 1, 1)], "Only 0"),
])
async def test_a_stale_basket_buys_nothing(api, inventory, lines, why):
    r = await api.post("/shop/orders", json=order(*[(s, min(n, 50), p) for s, n, p in lines], ("JAM-250", 1, 110)), headers=ASHA)
    assert r.status_code == 409 and why in r.json()["detail"]
    assert not inventory.sales


async def test_when_someone_takes_the_last_units_the_order_says_so_and_charges_for_the_rest(api, inventory):
    def rival():
        inventory.batches[0]["units"] = 1
    inventory.before_sale = rival
    r = (await api.post("/shop/orders", json=order(("MILK-1L", 3, 60), ("JAM-250", 1, 110)), headers=ASHA)).json()
    assert r["status"] == "placed" and r["total"] == 110
    assert next(i for i in r["items"] if i["sku"] == "MILK-1L")["missing"] == 3


async def test_nothing_left_at_all_is_a_failed_order(api, inventory):
    inventory.before_sale = lambda: inventory.batches[0].update(units=0)
    r = await api.post("/shop/orders", json=order(("MILK-1L", 3, 60)), headers=ASHA)
    assert r.status_code == 409


async def test_an_order_cut_short_is_finished_later(api, inventory):
    from datetime import timedelta

    from app import orders

    def cut():
        inventory.is_down = True
    inventory.before_sale = cut
    body = order(("MILK-1L", 3, 60), ("JAM-250", 1, 110))
    assert (await api.post("/shop/orders", json=body, headers=ASHA)).status_code == 503
    inventory.is_down, inventory.before_sale = False, lambda: None
    await orders.finish_interrupted(older_than=timedelta(0))
    mine = (await api.get("/shop/orders", headers=ASHA)).json()
    assert mine[0]["status"] == "placed" and mine[0]["total"] == 290
    assert inventory.units("B-MILK-003") == 37


async def test_people_see_only_their_own_orders(api):
    body = order(("MILK-1L", 1, 60))
    await api.post("/shop/orders", json=body, headers=ASHA)
    assert (await api.get("/shop/orders", headers=RAVI)).json() == []
    assert (await api.post("/shop/orders", json=body, headers=RAVI)).status_code == 409


@pytest.mark.parametrize("bad", [
    {"lines": []}, {"lines": [{"sku": "MILK-1L", "units": 0, "price": 60}]},
    {"lines": [{"sku": "MILK-1L", "units": -5, "price": 60}]}, {"lines": [{"sku": "MILK-1L", "units": 1, "price": 60}] * 2},
])
async def test_broken_orders_are_refused(api, inventory, bad):
    r = await api.post("/shop/orders", json={"id": str(uuid.uuid4())} | bad, headers=ASHA)
    assert r.status_code == 422 and not inventory.sales


async def test_each_role_has_its_own_doors(api):
    for path, allowed in {
        "/shop/catalogue": [ASHA], "/shop/orders": [ASHA], "/business/profile": [CAFE], "/business/orders": [CAFE],
        "/business/requirements": [CAFE], "/business/window": [CAFE, BOSS], "/manage/businesses": [BOSS],
        "/manage/orders": [BOSS, CLERK], "/manage/documents/x": [BOSS],
    }.items():
        for who in (ASHA, CAFE, BOSS, CLERK):
            status = (await api.get(path, headers=who)).status_code
            assert (status != 403) is (who in allowed), (path, who["X-User-Role"], status)
        assert (await api.get(path)).status_code == 422, path  # nobody is named: not through nginx


async def test_staff_hand_orders_over(api):
    placed = (await api.post("/shop/orders", json=order(("MILK-1L", 1, 60)), headers=ASHA)).json()
    assert (await api.post(f"/manage/orders/{placed['id']}/collected", headers=CLERK)).status_code == 403
    assert (await api.post(f"/manage/orders/{placed['id']}/collected", headers=BOSS)).json()["status"] == "collected"
    assert (await api.post("/manage/orders/none/collected", headers=BOSS)).status_code == 404
