import pytest

from app import ids


@pytest.mark.parametrize("kind,number", [
    ("pan", "AAPFU0939F"), ("gstin", "27AAPFU0939F1ZV"), ("udyam", "UDYAM-MH-01-0000001"),
    ("shop_licence", "MH/SE/2024/00123"), ("aadhaar", "234123412346"),
])
def test_well_formed_numbers_pass(kind, number):
    assert ids.problem(kind, number) is None


@pytest.mark.parametrize("kind,number", [
    ("pan", "AAPFU09399"), ("pan", "AAPXU0939F"),
    ("gstin", "27AAPFU0939F1ZW"),  # wrong check character
    ("gstin", "99AAPFU0939F1ZV"),  # no such state
    ("aadhaar", "234123412347"), ("aadhaar", "123412341234"), ("aadhaar", "2341"),
    ("udyam", "UDYAM-MH-1-1"), ("shop_licence", "none"), ("shop_licence", ""),
])
def test_malformed_numbers_are_explained(kind, number):
    assert ids.problem(kind, number)


@pytest.mark.parametrize("position", range(12))
def test_one_wrong_digit_breaks_an_aadhaar(position):
    number = "234123412346"
    wrong = number[:position] + str((int(number[position]) + 1) % 10) + number[position + 1:]
    assert not ids.verhoeff_ok(wrong)


def test_numbers_are_cleaned_as_people_type_them():
    assert ids.clean("aadhaar", " 2341 2341-2346 ") == "234123412346"
    assert ids.clean("gstin", "27aapfu0939f1zv") == "27AAPFU0939F1ZV"
    assert ids.clean("shop_licence", "mh/se  12") == "MH/SE 12"


def test_a_number_is_found_despite_spaces_and_misread_letters():
    assert ids.appears_in("234123412346", "Name\n2341 2341 2346\nIndia")
    assert ids.appears_in("AAPFU0939F", "PAN: AAPFUO939F")
    assert not ids.appears_in("AAPFU0939F", "PAN: BBPFU0939F")


def test_a_name_is_found_when_most_of_its_words_are():
    assert ids.name_appears("Green Leaf Cafe", "Trade name: GREEN LEAF CAFE PVT LTD")
    assert not ids.name_appears("Green Leaf Cafe", "Trade name: Blue Moon Traders")
