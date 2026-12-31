"""storefront (B, :8011): the shop for customers, the portal for businesses, and what managers need to run both.

The browser reaches it only through the web app's nginx, which asks auth who is signed in and sends that along in the
X-User-* headers. Each endpoint here decides which role may use it.
"""
import asyncio
import re
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text, update

from dsd_common.db import create_tables
from dsd_common.log import get_logger
from dsd_common.metrics import instrument

from . import addon, agent_client, documents, ids, kyc, negotiator, orders, stock, window
from .models import (
    SCHEMA,
    Base,
    Business,
    Deal,
    DemoWindow,
    Document,
    OfferAsk,
    Order,
    OrderLine,
    Session,
    engine,
    utc_now,
)
from .settings import settings

SERVICE = "storefront"
log = get_logger(SERVICE, settings.log_level)
_reading = asyncio.Semaphore(2)  # reading documents is slow and uses a whole processor
UPGRADES = ("ALTER TABLE deal ADD COLUMN IF NOT EXISTS origin varchar NOT NULL DEFAULT 'buyer'",
            "ALTER TABLE deal ADD COLUMN IF NOT EXISTS pitch text",
            "ALTER TABLE deal ADD COLUMN IF NOT EXISTS category varchar")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await create_tables(engine, Base.metadata, schema=SCHEMA)
    if engine.dialect.name == "postgresql":  # columns added after the table first shipped (D70)
        async with engine.begin() as conn:
            for statement in UPGRADES:
                await conn.execute(text(statement))
    task = asyncio.create_task(orders.keep_finishing())
    yield
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await stock.client.aclose()
    await engine.dispose()


app = FastAPI(title=SERVICE, description="Customer shop, business portal and KYC", lifespan=lifespan)
instrument(app)


@app.exception_handler(stock.Unavailable)
async def _inventory_away(_: Request, e: stock.Unavailable):
    log.warning("inventory unavailable: %s", e)
    return JSONResponse({"detail": "The shelf cannot be read right now. Try again in a minute."}, 503)


# --- Who is asking

class Person(BaseModel):
    id: str
    email: str
    role: str


def person(x_user_id: Annotated[str, Header()], x_user_email: Annotated[str, Header()],
           x_user_role: Annotated[str, Header()]) -> Person:
    return Person(id=x_user_id, email=x_user_email, role=x_user_role)


def only(*roles: str):
    def check(who: Annotated[Person, Depends(person)]) -> Person:
        if who.role not in roles:
            raise HTTPException(403, "Your account cannot use this page.")
        return who
    return Depends(check)


Customer = Annotated[Person, only("customer")]
Trader = Annotated[Person, only("business")]
Manager = Annotated[Person, only("manager")]


async def approved(who: Trader) -> Business:
    async with Session() as s:
        business = await s.scalar(select(Business).where(Business.owner_id == who.id))
    if business is None or business.status != "approved":
        raise HTTPException(403, "A manager must approve your business before you can order.")
    return business


Approved = Annotated[Business, Depends(approved)]


def wall_clock() -> datetime:
    return utc_now()


async def current_window(now: Annotated[datetime, Depends(wall_clock)]) -> window.Window:
    async with Session() as s:
        return window.at(now, await s.get(DemoWindow, 1))


Now = Annotated[window.Window, Depends(current_window)]


def needs_open(now: Now) -> window.Window:
    if now.slot is None:
        raise HTTPException(409, "The ordering window is closed.")
    return now


Open = Annotated[window.Window, Depends(needs_open)]


@app.get("/health")
async def health() -> dict:
    return {"service": SERVICE, "status": "ok"}


# --- Orders, for both kinds of buyer

class OrderItem(BaseModel):
    sku: str
    name: str
    units: int  # what the buyer gets
    missing: int  # sold to somebody else a moment earlier
    pack_size: int | None
    total: float


class OrderView(BaseModel):
    id: str
    code: str  # said at the counter
    kind: Literal["shop", "business"]
    email: str
    name: str | None
    slot: str | None
    status: Literal["placing", "placed", "failed", "collected"]
    created_at: datetime
    items: list[OrderItem]
    total: float


def view(order: Order) -> OrderView:
    items: dict[str, OrderItem] = {}
    for line in order.lines:
        got = line.units if line.status != "short" else 0
        item = items.setdefault(line.sku, OrderItem(sku=line.sku, name=line.name, units=0, missing=0,
                                                    pack_size=line.pack_size, total=0))
        item.units += got
        item.missing += line.units - got
        item.total += got * line.unit_price
    for item in items.values():
        item.total = round(item.total, 2)
    return OrderView(id=order.id, code=order.id[:6].upper(), kind=order.kind, email=order.email, name=order.name,
                     slot=order.slot, status=order.status, created_at=order.created_at, items=list(items.values()),
                     total=round(sum(i.total for i in items.values()), 2))


async def _orders(*where, limit: int = 50) -> list[OrderView]:
    async with Session() as s:
        rows = await s.scalars(select(Order).where(*where).order_by(Order.created_at.desc()).limit(limit))
        return [view(o) for o in rows]


async def _repeated(order_id: uuid.UUID, owner_id: str) -> OrderView | None:
    """The browser sends an order again when the first answer got lost."""
    async with Session() as s:
        order = await s.get(Order, str(order_id))
    if order is None:
        return None
    if order.owner_id != owner_id:
        raise HTTPException(409, "This order number is taken.")
    return view(await orders.finish(order.id))


def _done(order: Order) -> OrderView:
    if order.status == "failed":
        raise HTTPException(409, "Somebody else took the last ones. Nothing was ordered.")
    return view(order)


# --- The shop

class ShopItem(BaseModel):
    sku: str
    name: str
    category: str
    price: float
    list_price: float
    units: int
    is_last_day: bool
    is_top_pick: bool


TOP_PICKS = 8


@app.get("/shop/catalogue")
async def shop_catalogue(_: Customer) -> list[ShopItem]:
    shelf, best = await asyncio.gather(stock.shelf(), stock.popular())
    picks = [sku for sku in best if sku in shelf.items and shelf.items[sku].units][:TOP_PICKS]
    order = {sku: n for n, sku in enumerate(picks)}
    items = sorted(shelf.items.values(), key=lambda i: (i.units == 0, order.get(i.sku, TOP_PICKS), i.name))
    return [ShopItem(sku=i.sku, name=i.name, category=i.category, price=i.price, list_price=i.list_price,
                     units=i.units, is_last_day=0 < i.hours_left <= 24, is_top_pick=i.sku in order) for i in items]


class ShopLine(BaseModel):
    sku: str
    units: int = Field(gt=0, le=50)
    price: float  # what the page showed


class AddOnLine(BaseModel):
    """One unit of the extra the basket was offered."""
    sku: str
    price: float  # what the page showed


class ShopOrder(BaseModel):
    id: uuid.UUID
    lines: list[ShopLine] = Field(min_length=1, max_length=50)
    add_on: AddOnLine | None = None


class BasketLine(BaseModel):
    sku: str
    units: int = Field(gt=0, le=50)


class BasketIn(BaseModel):
    lines: list[BasketLine] = Field(min_length=1, max_length=50)
    prefer: str | None = None  # the extra already taken, so it does not change under the customer


class AddOnView(BaseModel):
    sku: str
    name: str
    category: str
    price: float
    usual_price: float
    goes_with: str


def _no_repeats(skus: list[str]) -> None:
    if len(set(skus)) != len(skus):
        raise HTTPException(422, "Each product may be in the order once.")


@app.post("/shop/add-on")
async def shop_add_on(body: BasketIn, _: Customer) -> AddOnView | None:
    """One low-price extra for this basket, or nothing. It reserves nothing."""
    _no_repeats([line.sku for line in body.lines])
    extra = addon.pick(await stock.shelf(), {line.sku: line.units for line in body.lines}, body.prefer)
    return extra and AddOnView(sku=extra.item.sku, name=extra.item.name, category=extra.item.category,
                               price=extra.price, usual_price=extra.item.price, goes_with=extra.goes_with)


@app.post("/shop/orders", status_code=201)
async def shop_order(body: ShopOrder, who: Customer) -> OrderView:
    if repeated := await _repeated(body.id, who.id):
        return repeated
    _no_repeats([line.sku for line in body.lines])
    shelf = await stock.shelf()
    lines = []
    for wanted in body.lines:
        item = shelf.items.get(wanted.sku)
        if item is None or item.units < wanted.units:
            left = item.units if item else 0
            raise HTTPException(409, f"Only {left} of {item.name if item else wanted.sku} left. Change your basket.")
        if abs(item.price - wanted.price) > 0.005:
            raise HTTPException(409, f"The price of {item.name} is now ₹{item.price:g}. Look at your basket again.")
        lines += orders.lines_for(item, wanted.units, item.price, len(lines))
    if body.add_on:
        extra = addon.pick(shelf, {line.sku: line.units for line in body.lines}, body.add_on.sku)
        if extra is None or extra.item.sku != body.add_on.sku or abs(extra.price - body.add_on.price) > 0.005:
            raise HTTPException(409, "The low-price extra has changed. Look at your basket again.")
        lines += orders.lines_for(extra.item, 1, extra.price, len(lines))
    return _done(await orders.place(Order(
        id=str(body.id), kind="shop", owner_id=who.id, email=who.email, status="placing", sim_day=shelf.day,
        sim_hour=shelf.hour, lines=lines)))


@app.get("/shop/orders")
async def my_shop_orders(who: Customer) -> list[OrderView]:
    return await _orders(Order.owner_id == who.id, Order.kind == "shop")


# --- A business registers

class BusinessView(BaseModel):
    """What the business itself sees: never the agent's findings, which would teach how to pass them."""
    name: str
    type: str
    status: Literal["waiting", "approved", "rejected"]
    note: str | None
    submitted_at: datetime


class Requirements(BaseModel):
    ids: dict[str, str]
    proofs: dict[str, str]
    types: list[dict]


@app.get("/business/requirements")
async def requirements(_: Trader) -> Requirements:
    return Requirements(ids=kyc.ID_KINDS, proofs=kyc.PROOFS, types=[
        {"id": key, "label": label, "proofs": list(proofs)} for key, (label, proofs) in kyc.TYPES.items()])


@app.get("/business/profile")
async def profile(who: Trader) -> BusinessView | None:
    async with Session() as s:
        business = await s.scalar(select(Business).where(Business.owner_id == who.id))
    return business and BusinessView.model_validate(business, from_attributes=True)


async def _document(upload: UploadFile, what: str) -> tuple[bytes, str]:
    data = await upload.read(documents.MAX_BYTES + 1)
    if len(data) > documents.MAX_BYTES:
        raise HTTPException(413, f"The {what} document is larger than 5 MB.")
    media = documents.media_type(data)
    if media is None:
        raise HTTPException(422, f"The {what} document must be a PDF, JPG or PNG file.")
    return data, media


Line = Annotated[str, Form(min_length=2, max_length=120)]


@app.post("/business/profile", status_code=201)
async def register(
    who: Trader, name: Line, contact: Line, phone: Annotated[str, Form(max_length=20)],
    type: Annotated[str, Form()], id_kind: Annotated[Literal["pan", "aadhaar"], Form()],
    id_number: Annotated[str, Form(max_length=40)], proof_kind: Annotated[str, Form()],
    proof_number: Annotated[str, Form(max_length=60)], id_file: Annotated[UploadFile, File()],
    proof_file: Annotated[UploadFile, File()],
) -> BusinessView:
    """Send or, after a rejection, send again. The KYC agent checks it now; then it waits for a manager."""
    async with Session() as s:
        old = await s.scalar(select(Business).where(Business.owner_id == who.id))
    if old and old.status != "rejected":
        raise HTTPException(409, "Your business is already registered.")
    if type not in kyc.TYPES or proof_kind not in kyc.TYPES[type][1]:
        raise HTTPException(422, "This proof is not accepted for your kind of business.")
    if not re.fullmatch(r"(?:\+?91[ -]?)?[6-9]\d{4}[ -]?\d{5}", phone.strip()):
        raise HTTPException(422, "Enter a 10-digit Indian mobile number.")
    id_number, proof_number = ids.clean(id_kind, id_number), ids.clean(proof_kind, proof_number)
    if wrong := ids.problem(id_kind, id_number) or ids.problem(proof_kind, proof_number):
        raise HTTPException(422, wrong)
    id_data, id_media = await _document(id_file, kyc.ID_KINDS[id_kind])
    proof_data, proof_media = await _document(proof_file, kyc.PROOFS[proof_kind])

    async with _reading:
        id_text = await run_in_threadpool(documents.read_text, id_data)
        proof_text = await run_in_threadpool(documents.read_text, proof_data)
    async with Session() as s:
        is_reused = await s.scalar(select(Business.id).where(
            Business.proof_number == proof_number, Business.owner_id != who.id, Business.status != "rejected").limit(1))
    checks = kyc.review(kyc.Application(name, type, id_kind, id_number, proof_kind, proof_number, id_data, proof_data),
                        id_text, proof_text, is_reused is not None)
    summary = await kyc.summarise(checks)

    async with Session.begin() as s:
        business = await s.scalar(select(Business).where(Business.owner_id == who.id).with_for_update())
        if business is None:
            business = Business(owner_id=who.id)
            s.add(business)
        elif business.status != "rejected":
            raise HTTPException(409, "Your business is already registered.")
        business.email, business.name, business.contact, business.phone = who.email, name.strip(), contact.strip(), phone.strip()
        business.type, business.status = type, "waiting"
        business.id_kind, business.id_last4 = id_kind, id_number[-4:]
        business.proof_kind, business.proof_number = proof_kind, proof_number
        business.checks, business.recommendation, business.summary = checks, kyc.recommend(checks), summary
        business.submitted_at, business.decided_by, business.decided_at, business.note = utc_now(), None, None, None
        business.documents = [Document(kind="identity", media_type=id_media, data=id_data),
                              Document(kind="registration", media_type=proof_media, data=proof_data)]
    log.info("business waits for a manager, the agent advises: %s", business.recommendation)
    return BusinessView.model_validate(business, from_attributes=True)


# --- A business buys

class WindowView(BaseModel):
    slot: Literal["morning", "night"] | None
    closes_at: datetime | None
    next_slot: Literal["morning", "night"]
    next_opens_at: datetime
    is_demo: bool


@app.get("/business/window")
async def business_window(_: Annotated[Person, only("business", "manager")], now: Now) -> WindowView:
    return WindowView.model_validate(asdict(now))


class PackItem(BaseModel):
    sku: str
    name: str
    category: str
    pack_size: int
    pack_price: float
    unit_price: float  # one unit on the shelf, to compare with
    packs: int


@app.get("/business/catalogue")
async def business_catalogue(_: Approved, now: Open) -> list[PackItem]:
    """What can be ordered in this window. In the evening it is what the day has left."""
    shelf = await stock.shelf()
    items = sorted(shelf.items.values(), key=lambda i: (i.packs == 0, i.name))
    return [PackItem(sku=i.sku, name=i.name, category=i.category, pack_size=i.pack_size, pack_price=i.pack_price,
                     unit_price=i.price, packs=i.packs) for i in items]


class PackLine(BaseModel):
    sku: str
    packs: int = Field(gt=0, le=100)
    pack_price: float
    deal_id: str | None = None


class PackOrder(BaseModel):
    id: uuid.UUID
    lines: list[PackLine] = Field(min_length=1, max_length=50)


@app.post("/business/orders", status_code=201)
async def business_order(body: PackOrder, who: Trader, business: Approved, now: Now) -> OrderView:
    if repeated := await _repeated(body.id, who.id):  # also after the window has closed
        return repeated
    needs_open(now)
    _no_repeats([line.sku for line in body.lines])
    shelf = await stock.shelf()
    lines, deal_ids = [], []
    for wanted in body.lines:
        item = shelf.items.get(wanted.sku)
        if item is None or item.packs < wanted.packs:
            left = item.packs if item else 0
            raise HTTPException(409, f"Only {left} packs of {item.name if item else wanted.sku} left. Change your order.")
        price = item.pack_price
        if wanted.deal_id:
            async with Session() as s:
                deal = await s.get(Deal, wanted.deal_id)
            if (deal is None or deal.business_id != business.id or deal.slot_id != now.slot_id
                    or deal.status != "agreed" or deal.sku != wanted.sku or deal.packs != wanted.packs):
                raise HTTPException(409, f"The agreed price for {item.name} is no longer valid.")
            price = deal.asking
            deal_ids.append(deal.id)
        elif abs(price - wanted.pack_price) > 0.005:
            raise HTTPException(409, f"A pack of {item.name} is now ₹{price:g}. Look at your order again.")
        lines += orders.lines_for(item, wanted.packs * item.pack_size, price / item.pack_size, len(lines), item.pack_size)

    async def use_deals(s) -> None:
        """In the order's own transaction: two orders at once cannot both use one deal."""
        for deal_id in deal_ids:
            used = await s.execute(update(Deal).where(Deal.id == deal_id, Deal.status == "agreed").values(status="ordered"))
            if not used.rowcount:
                raise HTTPException(409, "This agreed price was already used.")

    return _done(await orders.place(Order(
        id=str(body.id), kind="business", owner_id=who.id, email=who.email, name=business.name, slot=now.slot,
        status="placing", sim_day=shelf.day, sim_hour=shelf.hour, lines=lines), use_deals))


@app.get("/business/orders")
async def my_business_orders(who: Trader) -> list[OrderView]:
    return await _orders(Order.owner_id == who.id, Order.kind == "business")


# --- The negotiator, at night only

class DealView(BaseModel):
    id: str
    sku: str
    name: str
    pack_size: int
    packs: int
    pack_price: float
    asking: float
    status: Literal["open", "final", "agreed", "ordered"]
    offers_left: int
    messages: list[dict]
    origin: Literal["buyer", "agent"] = "buyer"
    pitch: str | None = None


def deal_view(d: Deal) -> DealView:
    return DealView(id=d.id, sku=d.sku, name=d.name, pack_size=d.pack_size, packs=d.packs, pack_price=d.pack_price,
                    asking=d.asking, status=d.status, offers_left=negotiator.ROUNDS - d.round, messages=d.messages,
                    origin=d.origin or "buyer", pitch=d.pitch)


class DealStart(BaseModel):
    sku: str
    packs: int = Field(gt=0, le=100)


class DealOffer(BaseModel):
    price: float = Field(gt=0, le=1_000_000)  # for one pack
    text: str = Field(default="", max_length=300)


def needs_night(now: Open) -> window.Window:
    if now.slot != "night":
        raise HTTPException(409, "You can bargain in the night window only, from 10 to 11 pm.")
    return now


Night = Annotated[window.Window, Depends(needs_night)]


@app.get("/business/deals")
async def my_deals(business: Approved, now: Now) -> list[DealView]:
    if now.slot_id is None:
        return []
    async with Session() as s:
        rows = await s.scalars(select(Deal).where(Deal.business_id == business.id, Deal.slot_id == now.slot_id)
                               .order_by(Deal.created_at))
        return [deal_view(d) for d in rows]


@app.post("/business/deals", status_code=201)
async def start_deal(body: DealStart, business: Approved, now: Night) -> DealView:
    """One bargain per product and night, so nobody can start again until the answer suits them."""
    item = (await stock.shelf()).items.get(body.sku)
    if item is None or item.packs < body.packs:
        raise HTTPException(409, f"Only {item.packs if item else 0} packs are left.")
    async with Session.begin() as s:
        await s.scalar(select(Business.id).where(Business.id == business.id).with_for_update())  # one at a time
        if await s.scalar(select(Deal.id).where(Deal.business_id == business.id, Deal.slot_id == now.slot_id,
                                                Deal.sku == body.sku)):
            raise HTTPException(409, f"You have already bargained over {item.name} tonight.")
        deal = Deal(business_id=business.id, slot_id=now.slot_id, sku=item.sku, name=item.name,
                    category=item.category, pack_size=item.pack_size, packs=body.packs, pack_price=item.pack_price, asking=item.pack_price,
                    limit=negotiator.limit_for(item, body.packs), round=0, status="open", messages=[
                        {"from": "store", "text": f"{item.name}, {body.packs} × pack of {item.pack_size}. A pack is "
                         f"{negotiator.rupees(item.pack_price)}. What would you pay?"}])
        s.add(deal)
    return deal_view(deal)


async def _my_deal(s, deal_id: str, business: Business, now: window.Window) -> Deal:
    deal = await s.scalar(select(Deal).where(Deal.id == deal_id).with_for_update())
    if deal is None or deal.business_id != business.id:
        raise HTTPException(404, "There is no such deal.")
    if deal.slot_id != now.slot_id:
        raise HTTPException(409, "That was another night. Start again.")
    return deal


@app.post("/business/deals/{deal_id}/offers")
async def make_offer(deal_id: str, body: DealOffer, business: Approved, now: Night) -> DealView:
    async with Session.begin() as s:
        deal = await _my_deal(s, deal_id, business, now)
        if deal.status != "open":
            raise HTTPException(409, "The bargaining over this product has ended.")
        deal.round += 1
        item = (await stock.shelf()).items.get(deal.sku)
        agent = await agent_client.move(deal, item, body.price, body.text)  # D69; None: the fixed schedule
        deal.status, deal.asking = negotiator.answer(deal.pack_price, deal.asking, deal.limit, body.price, deal.round,
                                                     agent.give_way if agent else None)
        said = f"{negotiator.rupees(body.price)} a pack." + (f" {body.text.strip()}" if body.text.strip() else "")
        reply = await negotiator.speak(deal.status, deal.name, deal.packs, deal.asking, body.price,
                                       "" if agent and agent.screened else body.text, agent.angle if agent else "")
        deal.messages = [*deal.messages, {"from": "buyer", "text": said}, {"from": "store", "text": reply}]
    return deal_view(deal)


AT_RISK_HOURS = 48  # the products the agent may offer: what limit_for already treats as urgent


@app.get("/business/offers")
async def agent_offers(business: Approved, now: Night) -> list[DealView]:
    """The B2B agent's offers to this business tonight (D70): asked once per window, then kept as ordinary deals the
    business can take, bargain over or ignore. Code sets each opening price from the agent's share, never below the
    limit. Without the agent there are none. Since D72 the ask is recorded in the database, so a restart does not
    ask the agent again."""
    async with Session() as s:
        asked = await s.get(OfferAsk, (business.id, now.slot_id))
    if asked is None:
        await _make_offers(business, now)
    async with Session() as s:
        rows = await s.scalars(select(Deal).where(Deal.business_id == business.id, Deal.slot_id == now.slot_id,
                                                  Deal.origin == "agent").order_by(Deal.created_at))
        return [deal_view(d) for d in rows]


async def _make_offers(business: Business, now: window.Window) -> None:
    items = [i for i in (await stock.shelf()).items.values() if i.packs > 0 and i.hours_left <= AT_RISK_HOURS]
    picks = []
    if items:
        async with Session() as s:
            past = list(await s.scalars(select(OrderLine.sku).join(Order).where(Order.owner_id == business.owner_id)
                                        .distinct().limit(50)))
        picks = await agent_client.offers(business.type, past, items)
    by_sku = {i.sku: i for i in items}
    async with Session.begin() as s:
        await s.scalar(select(Business.id).where(Business.id == business.id).with_for_update())  # one at a time
        if await s.get(OfferAsk, (business.id, now.slot_id)):
            return  # another request asked meanwhile
        s.add(OfferAsk(business_id=business.id, slot_id=now.slot_id))
        taken = set(await s.scalars(select(Deal.sku).where(Deal.business_id == business.id,
                                                           Deal.slot_id == now.slot_id)))
        for p in picks:
            item = by_sku.get(p.sku)
            if item is None or p.sku in taken:
                continue  # the business already bargains over it tonight
            packs = max(1, min(p.packs, item.packs))
            limit = negotiator.limit_for(item, packs)
            price = negotiator.opening(item.pack_price, limit, p.give_way)
            s.add(Deal(business_id=business.id, slot_id=now.slot_id, sku=item.sku, name=item.name,
                       category=item.category, pack_size=item.pack_size, packs=packs, pack_price=item.pack_price,
                       asking=price, limit=limit, round=0, status="open", origin="agent", pitch=p.pitch or None,
                       messages=[{"from": "store", "text": negotiator.offer_text(item.name, packs, item.pack_size,
                                                                                  price, item.pack_price, p.pitch)}]))
            taken.add(p.sku)


@app.post("/business/deals/{deal_id}/accept")
async def accept_offer(deal_id: str, business: Approved, now: Night) -> DealView:
    """Take the price the negotiator asks now."""
    async with Session.begin() as s:
        deal = await _my_deal(s, deal_id, business, now)
        if deal.status in ("open", "final"):
            deal.status = "agreed"
            deal.messages = [*deal.messages, {"from": "buyer", "text": f"I'll take it at {negotiator.rupees(deal.asking)}."},
                             {"from": "store", "text": negotiator.plain("agreed", deal.name, deal.packs, deal.asking)}]
    return deal_view(deal)


# --- For managers

class DocumentView(BaseModel):
    id: str
    kind: Literal["identity", "registration"]


class BusinessReview(BusinessView):
    id: str
    email: str
    contact: str
    phone: str
    type_label: str
    id_label: str
    proof_label: str
    recommendation: Literal["approve", "check", "reject"]
    summary: str
    checks: list[dict]
    documents: list[DocumentView]
    decided_by: str | None


def review_view(b: Business) -> BusinessReview:
    return BusinessReview(
        id=b.id, name=b.name, type=b.type, status=b.status, note=b.note, submitted_at=b.submitted_at, email=b.email,
        contact=b.contact, phone=b.phone, type_label=kyc.TYPES[b.type][0],
        id_label=f"{kyc.ID_KINDS[b.id_kind]} ending {b.id_last4}", proof_label=f"{kyc.PROOFS[b.proof_kind]} {b.proof_number}",
        recommendation=b.recommendation, summary=b.summary, checks=b.checks, decided_by=b.decided_by,
        documents=[DocumentView(id=d.id, kind=d.kind) for d in b.documents])


@app.get("/manage/businesses")
async def businesses(_: Manager) -> list[BusinessReview]:
    async with Session() as s:
        rows = await s.scalars(select(Business).order_by(Business.submitted_at.desc()))
        return [review_view(b) for b in rows]


@app.get("/manage/documents/{document_id}")
async def document(document_id: str, who: Manager) -> Response:
    async with Session() as s:
        row = (await s.execute(select(Document.data, Document.media_type).where(Document.id == document_id))).first()
    if row is None:
        raise HTTPException(404, "This document is no longer kept.")
    log.info("document %s opened by %s", document_id, who.id)
    return Response(row.data, media_type=row.media_type,
                    headers={"Content-Disposition": "inline", "Cache-Control": "no-store"})


class DecisionIn(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=300)


@app.post("/manage/businesses/{business_id}/decision")
async def decide(business_id: str, body: DecisionIn, who: Manager) -> BusinessReview:
    """The person's decision. The copy of the Aadhaar or PAN card is deleted with it: nobody needs it any more."""
    note = body.note.strip()
    if not body.approve and not note:
        raise HTTPException(422, "Say why, so the business knows what to correct.")
    async with Session.begin() as s:
        business = await s.scalar(select(Business).where(Business.id == business_id).with_for_update())
        if business is None:
            raise HTTPException(404, "This business no longer exists.")
        if business.status != "waiting":
            raise HTTPException(409, f"This business was already {business.status}.")
        business.status = "approved" if body.approve else "rejected"
        business.decided_by, business.decided_at, business.note = who.email, utc_now(), note or None
        business.documents = [d for d in business.documents if d.kind != "identity"]
    log.info("business %s %s", business.id, business.status)
    return review_view(business)


class WindowIn(BaseModel):
    slot: Literal["morning", "night"] | None  # None: back to the usual hours


@app.put("/manage/window")
async def open_window(body: WindowIn, _: Manager, now: Annotated[datetime, Depends(wall_clock)]) -> WindowView:
    async with Session.begin() as s:
        demo = await s.get(DemoWindow, 1)
        if demo:
            await s.delete(demo)
            await s.flush()
        demo = body.slot and DemoWindow(id=1, slot=body.slot, opened_at=now, closes_at=now + window.DEMO_LASTS)
        if demo:
            s.add(demo)
    return WindowView.model_validate(asdict(window.at(now, demo or None)))


@app.get("/manage/orders")
async def all_orders(_: Annotated[Person, only("manager", "viewer")]) -> list[OrderView]:
    return await _orders(Order.status != "failed", limit=200)


@app.post("/manage/orders/{order_id}/collected")
async def collected(order_id: str, _: Manager) -> OrderView:
    async with Session.begin() as s:
        order = await s.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None:
            raise HTTPException(404, "There is no such order.")
        if order.status not in ("placed", "collected"):
            raise HTTPException(409, "This order is not ready yet.")
        order.status = "collected"
    return view(order)


# --- The agent's offers and what became of them (D72)

class AgentDealRow(BaseModel):
    id: str
    business: str
    business_type: str
    sku: str
    name: str
    category: str | None
    packs: int
    pack_price: float
    price: float  # the opening price while untouched, else the last price asked or agreed
    discount: float  # 1 - price / pack_price, a fraction
    rounds: int
    outcome: Literal["taken", "bargained", "no_deal", "ignored", "open"]
    ordered: bool
    recovered: float  # what an ordered offer brought in; food the store would otherwise have had to waste
    slot_id: str
    created_at: datetime


class AgentDealSummary(BaseModel):
    offers: int
    taken: int
    bargained: int
    no_deal: int
    ignored: int
    open: int
    recovered: float
    average_discount: float | None  # over offers the business agreed to


class AgentDeals(BaseModel):
    summary: AgentDealSummary
    offers: list[AgentDealRow]


def outcome_of(d: Deal, current_slot: str | None) -> str:
    """taken: agreed at the opening price; bargained: agreed after offers; no_deal: offers, no agreement; ignored:
    left untouched until the window closed; open: the window is still open and nothing is agreed yet."""
    if d.status in ("agreed", "ordered"):
        return "taken" if d.round == 0 else "bargained"
    if d.slot_id == current_slot:
        return "open"
    return "ignored" if d.round == 0 else "no_deal"


@app.get("/manage/agent-deals")
async def agent_deals(_: Annotated[Person, only("manager", "viewer")], now: Now) -> AgentDeals:
    """Every offer the B2B agent made, newest first, and what became of it. learning reads it as a viewer for the
    lessons it draws from offers; the limit stays out."""
    async with Session() as s:
        rows = (await s.execute(select(Deal, Business.name, Business.type).join(Business)
                                .where(Deal.origin == "agent").order_by(Deal.created_at.desc()).limit(500))).all()
    offers = []
    for d, name, kind in rows:
        outcome = outcome_of(d, now.slot_id)
        offers.append(AgentDealRow(
            id=d.id, business=name, business_type=kind, sku=d.sku, name=d.name, category=d.category, packs=d.packs,
            pack_price=d.pack_price, price=d.asking, discount=round(1 - d.asking / d.pack_price, 4) if d.pack_price else 0,
            rounds=d.round, outcome=outcome, ordered=d.status == "ordered",
            recovered=round(d.asking * d.packs, 2) if d.status == "ordered" else 0.0, slot_id=d.slot_id,
            created_at=d.created_at))
    agreed = [o for o in offers if o.outcome in ("taken", "bargained")]
    count = {k: sum(o.outcome == k for o in offers) for k in ("taken", "bargained", "no_deal", "ignored", "open")}
    return AgentDeals(offers=offers, summary=AgentDealSummary(
        offers=len(offers), **count, recovered=round(sum(o.recovered for o in offers), 2),
        average_discount=round(sum(o.discount for o in agreed) / len(agreed), 4) if agreed else None))
