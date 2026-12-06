from app.tokens import decode


def test_decode_roundtrip():
    assert decode(GOOD, KEY)["sub"] == "u1"
