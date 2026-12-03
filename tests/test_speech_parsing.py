"""Browser speech-to-text rarely adds commas, and often spells numbers out. These cases are the ones that used to fail."""
import pytest
from services import cataloger


def got(text):
    r = cataloger.extract(text)
    return r["dimensions"], r["material_cost"], r["asking_price"], r["labour_hours"]


@pytest.mark.parametrize("text, expected", [
    ("यह एक हाथ से बुनी साड़ी है 6 मीटर धागे की लागत 800 रुपये 5 दिन लगे कीमत 3500 रुपये", ("6 meter", 800.0, 3500.0, 30.0)),
    ("handmade clay pot 30 cm tall material cost 250 rupees took 2 days price 700 rupees", ("30 cm", 250.0, 700.0, 12.0)),
    ("blue cotton saree 6 meter long thread cost 800 rupees took 5 days price 3500 rupees", ("6 meter", 800.0, 3500.0, 30.0)),
    ("ਸਾੜੀ ਲਾਗਤ 800 ਰੁਪਏ 5 ਦਿਨ ਕੀਮਤ 3500 ਰੁਪਏ", (None, 800.0, 3500.0, 30.0)),
    ("saree material cost eight hundred rupees took five days price three thousand five hundred rupees", (None, 800.0, 3500.0, 30.0)),
    ("धागे की लागत आठ सौ रुपये पाँच दिन कीमत तीन हज़ार पाँच सौ रुपये", (None, 800.0, 3500.0, 30.0)),
    ("price Rs. 3,500 cost ₹800 size 6 x 4 feet took 12 hours", ("6 x 4 feet", 800.0, 3500.0, 12.0)),
])
def test_unpunctuated_and_spoken_numbers(text, expected):
    assert got(text) == expected


def test_centimetre_is_not_read_as_metre():
    assert cataloger.extract("मिट्टी का घड़ा 30 सेंटीमीटर ऊँचा")["dimensions"] == "30 cm"


def test_a_stray_one_is_not_a_price():
    assert got("one saree price 3500 rupees")[2] == 3500.0
