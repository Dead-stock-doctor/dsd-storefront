"""Orders. The units come off the shelf through inventory, which never sells the same unit twice."""
import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import stock
from .models import Order, OrderLine, Session, utc_now

log = logging.getLogger("storefront.orders")


async def finish(order_id: str) -> Order:
    """Take each line's units. Safe to repeat: a line keeps its result, and inventory knows each sale by its key."""
    async with Session.begin() as s:
        order = await s.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order.status != "placing":
            return order
        hour = (order.sim_day - 1) * 24 + order.sim_hour
        for line in order.lines:
            if line.status != "new":
                continue
            # The key ends in the hour, as learning reads it from there. "web-" tells the orchestrator who sold it.
            sold = await stock.sell(line.batch_id, line.units, line.unit_price,
                                    "b2b" if order.kind == "business" else "shelf", order.sim_day, order.sim_hour,
                                    f"web-{order.id}-{line.position}:{hour}")
            line.status = "sold" if sold else "short"
        order.status = "placed" if any(line.status == "sold" for line in order.lines) else "failed"
    log.info("order %s: %s", order.id, order.status)
    return order


async def place(order: Order, before_commit=None) -> Order:
    """Store the order first, then take the units, so a crash in between leaves something to finish."""
    try:
        async with Session.begin() as s:
            s.add(order)
            await s.flush()
            if before_commit:
                await before_commit(s)
    except IntegrityError:  # the same order was sent twice at once
        pass
    return await finish(order.id)


def lines_for(item: stock.Item, units: int, unit_price: float, first: int, pack_size: int | None = None) -> list[OrderLine]:
    return [OrderLine(position=first + i, batch_id=batch_id, sku=item.sku, name=item.name, units=n,
                      unit_price=unit_price, pack_size=pack_size, status="new")
            for i, (batch_id, n) in enumerate(item.take(units))]


async def finish_interrupted(older_than: timedelta = timedelta(seconds=30)) -> None:
    async with Session() as s:
        waiting = list(await s.scalars(select(Order.id).where(
            Order.status == "placing", Order.created_at < utc_now() - older_than)))
    for order_id in waiting:
        await finish(order_id)


async def keep_finishing(every: float = 20) -> None:
    while True:
        try:
            await finish_interrupted()
        except Exception as e:  # inventory or the database is away; the next turn tries again
            log.warning("unfinished orders wait: %r", e)
        await asyncio.sleep(every)
