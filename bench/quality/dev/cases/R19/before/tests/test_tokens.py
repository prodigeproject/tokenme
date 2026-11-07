from app.tokens import decode


def test_decode_rejects_tampered_token():
    with pytest.raises(InvalidSignature):
        decode(TAMPERED, KEY)


def test_decode_roundtrip():
    assert decode(GOOD, KEY)["sub"] == "u1"
