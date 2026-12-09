"""C1 - "cost" must be read as the artisan's material cost, never as the selling price.

Speech-to-text usually has no commas, so several cases below have no punctuation on purpose.
"""
import pytest

from services import cataloger


@pytest.mark.parametrize("text, cost, price", [
    ("cost 300 rupees, selling price 900 rupees", 300, 900),
    ("cost 300 rupees selling price 900 rupees", 300, 900),                 # no comma (typical speech output)
    ("the cost is 250 rupees and price is 700 rupees", 250, 700),
    ("price 900 rupees and cost 300 rupees", 300, 900),                     # price said first
    ("cost price 300 rupees", 300, None),                                   # "cost price" means the cost
    ("material cost 800 rupees, price 3500", 800, 3500),                    # the case that already worked
    ("cost 300", 300, None),
    ("price 900", None, 900),
    ("मेरी लागत 300 रुपये, बेचने की कीमत 900 रुपये", 300, 900),               # Hindi, with comma
    ("मेरी लागत 300 रुपये बेचने की कीमत 900 रुपये", 300, 900),                # Hindi, no comma
])
def test_cost_and_price_are_told_apart(text, cost, price):
    f = cataloger.extract(text)
    assert (f["material_cost"], f["asking_price"]) == (cost, price)


def test_the_word_costume_is_not_a_cost():
    f = cataloger.extract("red costume saree 6 metre")
    assert f["material_cost"] is None and f["asking_price"] is None and f["dimensions"] == "6 meter"


def test_catalog_api_no_longer_asks_for_the_price_when_cost_and_price_were_spoken(artisan):
    j = artisan.post("/api/catalog", json={"text": "red clay pot, cost 200 rupees and selling price 650 rupees"}).get_json()
    assert j["fields"]["material_cost"] == 200 and j["fields"]["asking_price"] == 650
    assert not any("price" in m.lower() for m in j["listing"]["missing"])
