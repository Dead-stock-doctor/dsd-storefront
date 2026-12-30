"""Asks the B2B agent how far to give way on a business's offer (D69). Optional: when the agent is off, slow or wrong,
the negotiator's fixed schedule answers, so bargaining never stops. The agent never learns the store's limit."""
import logging
from dataclasses import dataclass

import httpx

from .settings import settings

log = logging.getLogger("storefront.agent")
TIMEOUT_S = 8


@dataclass(frozen=True)
class Move:
    give_way: float  # share of the room between the opening pack price and the limit
    angle: str  # one sentence of argument, no numbers (the agent checks; the negotiator checks again)
    screened: bool  # the buyer's text was flagged by Prompt Shields: do not show it to a model
    decided_by: str


async def move(deal, item, offer: float, text: str) -> Move | None:
    if not settings.b2b_agent_url:
        return None
    body = {"sku": deal.sku, "name": deal.name, "category": item.category if item else "unknown",
            "packs": deal.packs, "packs_left": item.packs if item else deal.packs, "pack_size": deal.pack_size,
            "opening_price": deal.pack_price, "asking": deal.asking, "offer": offer, "round": deal.round,
            "hours_left": item.hours_left if item else 24.0, "buyer_text": text[:300],
            "history": [{"from": m["from"], "text": str(m["text"])[:600]} for m in deal.messages[-12:]]}
    try:
        async with httpx.AsyncClient(base_url=settings.b2b_agent_url, timeout=TIMEOUT_S) as c:
            r = await c.post("/bargain/turn", json=body)
            r.raise_for_status()
            m = r.json()
            share = float(m["give_way"])
            if not 0 <= share <= 1:
                raise ValueError("share out of range")
            return Move(share, str(m.get("angle", "")), bool(m.get("screened")), str(m.get("decided_by", "agent")))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.warning(f"b2b agent unavailable for bargaining ({type(e).__name__}); the fixed schedule answers")
        return None


@dataclass(frozen=True)
class Pick:
    sku: str
    packs: int
    give_way: float  # share of the way from the pack price to the limit for the opening offer
    pitch: str


async def offers(business_type: str, past_skus: list[str], items) -> list[Pick]:
    """The agent's picks for one business (D70); none when the agent is off, slow or wrong."""
    if not settings.b2b_agent_url or not items:
        return []
    body = {"business_type": business_type, "past_skus": past_skus[:50],
            "items": [{"sku": i.sku, "name": i.name, "category": i.category, "hours_left": i.hours_left,
                       "packs_left": i.packs, "pack_size": i.pack_size} for i in items][:40]}
    try:
        async with httpx.AsyncClient(base_url=settings.b2b_agent_url, timeout=TIMEOUT_S + 4) as c:
            r = await c.post("/offers/pick", json=body)
            r.raise_for_status()
            out = []
            for p in r.json()["picks"][:3]:
                share = float(p["give_way"])
                if not 0 <= share <= 1 or int(p["packs"]) < 1:
                    raise ValueError("pick out of range")
                out.append(Pick(str(p["sku"]), int(p["packs"]), share, str(p.get("pitch", ""))))
            return out
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        log.warning(f"b2b agent unavailable for offers ({type(e).__name__}); no offers tonight")
        return []
