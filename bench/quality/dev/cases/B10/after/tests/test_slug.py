from app.utils import slugify


def test_basic():
    assert slugify("A B") == "a-b"


def test_empty():
    assert slugify("") == ""
