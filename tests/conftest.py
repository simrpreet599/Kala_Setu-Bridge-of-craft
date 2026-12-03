"""Shared test fixtures. Each test gets its own empty database and upload folder."""
import io
import os
import sys

import pytest
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

PHONE = "9876543210"
PIN = "482913"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SEED_DEMO", raising=False)
    return create_app({"TESTING": True, "PIN_HASH_METHOD": "pbkdf2:sha256:1000"})   # fast hash; production uses scrypt


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def artisan(client):
    """A client that is already registered and signed in as a textile artisan from Punjab."""
    client.post("/register", data={"name": "Test Artisan", "phone": PHONE, "pin": PIN, "consent": "1", "state": "Punjab",
                                   "district": "Ropar", "craft": "textile", "language": "hi-IN"})
    return client


@pytest.fixture
def photo_bytes():
    """A plain-background photo with one coloured object, as PNG bytes."""
    im = Image.new("RGB", (800, 600), (235, 235, 235))
    ImageDraw.Draw(im).ellipse((250, 150, 550, 450), fill=(30, 60, 170))
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()
