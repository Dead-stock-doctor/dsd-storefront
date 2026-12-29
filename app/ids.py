"""Formats and check digits of the Indian ID and registration numbers a business gives us. Pure functions."""
import re

PAN = re.compile(r"[A-Z]{3}[ABCFGHJLPT][A-Z]\d{4}[A-Z]")
GSTIN = re.compile(r"(?:0[1-9]|[12]\d|3[0-8]|97)[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
UDYAM = re.compile(r"UDYAM-[A-Z]{2}-\d{2}-\d{7}")
LICENCE = re.compile(r"(?=.*\d)[A-Z0-9][A-Z0-9/ .-]{3,39}")
_BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# Verhoeff's scheme: multiplication in the dihedral group D5, and the permutation for each position.
_D = ("0123456789", "1234067895", "2340178956", "3401289567", "4012395678",
      "5987604321", "6598710432", "7659821043", "8765932104", "9876543210")
_P = ("0123456789", "1576283094", "5803796142", "8916043527", "9453126870", "4286573901", "2793806415", "7046913258")


def verhoeff_ok(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = int(_D[c][int(_P[i % 8][int(ch)])])
    return c == 0


def gstin_check_char(first14: str) -> str:
    total = 0
    for i, ch in enumerate(first14):
        n = _BASE36.index(ch) * (1 + i % 2)
        total += n // 36 + n % 36
    return _BASE36[-total % 36]


def clean(kind: str, number: str) -> str:
    text = re.sub(r"\s+", " ", number.strip().upper())
    return text if kind == "shop_licence" else text.replace(" ", "") if kind != "aadhaar" else re.sub(r"[ -]", "", text)


def problem(kind: str, number: str) -> str | None:
    """What is wrong with a cleaned number, in words for the person who typed it. None when it is well formed."""
    if kind == "pan":
        return None if PAN.fullmatch(number) else "A PAN has 10 characters, like ABCDE1234F."
    if kind == "aadhaar":
        ok = re.fullmatch(r"[2-9]\d{11}", number) and verhoeff_ok(number)
        return None if ok else "This Aadhaar number is not valid. Check its 12 digits."
    if kind == "gstin":
        ok = GSTIN.fullmatch(number) and gstin_check_char(number[:14]) == number[14]
        return None if ok else "This GSTIN is not valid. Check its 15 characters."
    if kind == "udyam":
        return None if UDYAM.fullmatch(number) else "A Udyam number looks like UDYAM-MH-01-0000001."
    return None if LICENCE.fullmatch(number) else "Enter the licence number as it is printed on the certificate."


_ALIKE = str.maketrans("OQILSBZG", "00115826")  # characters a text reader mixes up


def appears_in(number: str, text: str) -> bool:
    """Whether the number is printed in the text, allowing for spaces and for what text readers get wrong: letters
    read as similar digits, and one character read twice."""
    def flat(s: str) -> str:
        return re.sub(r"(.)\1+", r"\1", re.sub(r"[^A-Z0-9]", "", s.upper()).translate(_ALIKE))
    return flat(number) in flat(text)


def name_appears(name: str, text: str) -> bool:
    words = [w for w in re.findall(r"[a-z0-9]+", name.lower()) if len(w) > 2] or [name.lower()]
    found = text.lower()
    return sum(w in found for w in words) >= max(1, round(len(words) * 0.6))
