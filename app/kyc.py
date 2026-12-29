"""The KYC agent. It checks a business's papers and advises; a manager always decides.

Which registration proofs count depends on the kind of business. Documents are read on this server and never sent to a
model: the model sees only the list of checks, without names or numbers, and turns it into a short note.
"""
import hashlib
from dataclasses import dataclass
from typing import Literal

from . import ids, llm

Status = Literal["ok", "warn", "fail"]

PROOFS = {
    "gstin": "GSTIN",
    "shop_licence": "Shop and establishment licence",
    "udyam": "MSME / Udyam registration",
}
ID_KINDS = {"pan": "PAN", "aadhaar": "Aadhaar"}
# The first proof is the one we suggest.
TYPES: dict[str, tuple[str, tuple[str, ...]]] = {
    "grocery": ("Grocery or kirana store", ("shop_licence", "gstin", "udyam")),
    "cafe": ("Café or restaurant", ("shop_licence", "gstin")),
    "hotel": ("Hotel or caterer", ("gstin",)),
    "wholesale": ("Wholesaler or distributor", ("gstin",)),
    "home": ("Home kitchen or small maker", ("udyam", "gstin")),
}


@dataclass(frozen=True)
class Application:
    name: str
    type: str
    id_kind: str
    id_number: str
    proof_kind: str
    proof_number: str
    id_file: bytes
    proof_file: bytes


def _check(label: str, status: Status, detail: str) -> dict:
    return {"label": label, "status": status, "detail": detail}


def _printed(label: str, number: str, text: str | None) -> dict:
    if text is None:
        return _check(label, "warn", "The document could not be read. Compare the number by eye.")
    if ids.appears_in(number, text):
        return _check(label, "ok", "The number typed in is printed on the document.")
    return _check(label, "warn", "The number typed in was not found on the document. Compare them by eye.")


def review(a: Application, id_text: str | None, proof_text: str | None, is_reused: bool) -> list[dict]:
    """Every check, in the order a person would do them. The formats were checked when the form was sent."""
    id_name, proof_name = ID_KINDS[a.id_kind], PROOFS[a.proof_kind]
    checks = [
        _check("Right papers", "ok", f"{TYPES[a.type][0]}: {proof_name} is accepted."),
        _check(f"{id_name} number", "ok", "The format is right."
               if a.id_kind == "pan" else "The format and the check digit are right."),
        _check(f"{proof_name} number", *(
            ("warn", "Each state has its own format, so the number itself cannot be checked.")
            if a.proof_kind == "shop_licence" else
            ("ok", "The format and the check character are right." if a.proof_kind == "gstin" else "The format is right."))),
        _printed(f"{id_name} document", a.id_number, id_text),
        _printed(f"{proof_name} document", a.proof_number, proof_text),
    ]
    if proof_text is not None:
        found = ids.name_appears(a.name, proof_text)
        checks.append(_check("Business name", "ok" if found else "warn",
                             "The name is printed on the registration document." if found
                             else "The name was not found on the registration document."))
    if a.proof_kind == "gstin" and a.id_kind == "pan":
        same = a.proof_number[2:12] == a.id_number
        checks.append(_check("PAN inside the GSTIN", "ok" if same else "warn",
                             "It is the PAN given above." if same
                             else "It is a different PAN. That is normal for a company, not for a sole owner."))
    if hashlib.sha256(a.id_file).digest() == hashlib.sha256(a.proof_file).digest():
        checks.append(_check("Two documents", "fail", "The same file was sent for both documents."))
    if is_reused:
        checks.append(_check("Used once", "fail", "Another business here already uses this registration number."))
    return checks


def recommend(checks: list[dict]) -> str:
    found = {c["status"] for c in checks}
    return "reject" if "fail" in found else "check" if "warn" in found else "approve"


def plain_summary(checks: list[dict]) -> str:
    passed = sum(c["status"] == "ok" for c in checks)
    text = f"{passed} of {len(checks)} checks passed."
    odd = [c["label"] for c in checks if c["status"] != "ok"]
    if odd:
        text += f" Look at: {', '.join(odd)}."
    return text + " These checks do not ask the government's registers whether the numbers are real."


SYSTEM = (
    "You are a KYC assistant in a grocery store. In at most three short, plain sentences, tell the manager what the "
    "checks found and what to look at before deciding. Do not decide for them. Do not add facts."
)


async def summarise(checks: list[dict]) -> str:
    lines = "\n".join(f"- {c['label']}: {c['status']}. {c['detail']}" for c in checks)
    return await llm.write(SYSTEM, f"CHECKS:\n{lines}", longest=600) or plain_summary(checks)
