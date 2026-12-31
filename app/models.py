"""Tables of the `storefront` schema. Full Aadhaar and PAN numbers are never stored, only their last four characters."""
import uuid
from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, ForeignKey, LargeBinary, Text, TypeDecorator
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from dsd_common.db import get_engine, session_factory

from .settings import settings

SCHEMA = "storefront"


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid.uuid4())


class UtcDateTime(TypeDecorator):
    """Postgres keeps the time zone. SQLite, in the tests, drops it, so it is put back."""
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UtcDateTime}


class Business(Base):
    __tablename__ = "business"
    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(unique=True)
    email: Mapped[str]
    name: Mapped[str]
    contact: Mapped[str]
    phone: Mapped[str]
    type: Mapped[str]
    id_kind: Mapped[str]
    id_last4: Mapped[str]
    proof_kind: Mapped[str]
    proof_number: Mapped[str] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(index=True)  # waiting | approved | rejected
    recommendation: Mapped[str]  # what the KYC agent advises: approve | check | reject
    summary: Mapped[str] = mapped_column(Text)
    checks: Mapped[list] = mapped_column(JSON)
    submitted_at: Mapped[datetime] = mapped_column(default=utc_now)
    decided_by: Mapped[str | None]
    decided_at: Mapped[datetime | None]
    note: Mapped[str | None] = mapped_column(Text)
    documents: Mapped[list["Document"]] = relationship(cascade="all, delete-orphan", lazy="selectin")


class Document(Base):
    __tablename__ = "document"
    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    business_id: Mapped[str] = mapped_column(ForeignKey("business.id"), index=True)
    kind: Mapped[str]  # identity | registration
    media_type: Mapped[str]
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)


class Order(Base):
    __tablename__ = "shop_order"
    id: Mapped[str] = mapped_column(primary_key=True)  # made by the browser, so sending an order twice places it once
    kind: Mapped[str]  # shop | business
    owner_id: Mapped[str] = mapped_column(index=True)
    email: Mapped[str]
    name: Mapped[str | None]
    slot: Mapped[str | None]
    status: Mapped[str] = mapped_column(index=True)  # placing | placed | failed | collected
    sim_day: Mapped[int]
    sim_hour: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    lines: Mapped[list["OrderLine"]] = relationship(cascade="all, delete-orphan", lazy="selectin",
                                                    order_by="OrderLine.position")


class OrderLine(Base):
    """Units of one batch. An item bought from two batches has two lines."""
    __tablename__ = "order_line"
    order_id: Mapped[str] = mapped_column(ForeignKey("shop_order.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    batch_id: Mapped[str]
    sku: Mapped[str]
    name: Mapped[str]
    units: Mapped[int]
    unit_price: Mapped[float]
    pack_size: Mapped[int | None]
    status: Mapped[str] = mapped_column(default="new")  # new | sold | short


class Deal(Base):
    """One bargain over one product in one night window."""
    __tablename__ = "deal"
    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    business_id: Mapped[str] = mapped_column(ForeignKey("business.id"), index=True)
    slot_id: Mapped[str]
    sku: Mapped[str]
    name: Mapped[str]
    pack_size: Mapped[int]
    packs: Mapped[int]
    pack_price: Mapped[float]  # where the bargaining began
    asking: Mapped[float]  # what the negotiator wants for a pack now
    limit: Mapped[float]  # the lowest it may accept; never sent to the browser or to a model
    round: Mapped[int] = mapped_column(default=0)
    status: Mapped[str]  # open | final | agreed | ordered
    messages: Mapped[list] = mapped_column(JSON, default=list)
    origin: Mapped[str] = mapped_column(default="buyer")  # buyer: the business asked | agent: the B2B agent offered (D70)
    pitch: Mapped[str | None] = mapped_column(Text, default=None)  # the agent's sentence, no numbers
    category: Mapped[str | None] = mapped_column(default=None)  # for the agent's lessons from offers (D72)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class OfferAsk(Base):
    """A business was given the agent's offers in this window (D72): kept here, so a restart does not ask again."""
    __tablename__ = "offer_ask"
    business_id: Mapped[str] = mapped_column(ForeignKey("business.id"), primary_key=True)
    slot_id: Mapped[str] = mapped_column(primary_key=True)
    asked_at: Mapped[datetime] = mapped_column(default=utc_now)


class DemoWindow(Base):
    """A window a manager opened by hand. There is one row at most."""
    __tablename__ = "demo_window"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False, default=1)
    slot: Mapped[str]
    opened_at: Mapped[datetime]
    closes_at: Mapped[datetime]


engine = get_engine(settings.database_url, schema=SCHEMA)
Session = session_factory(engine)
