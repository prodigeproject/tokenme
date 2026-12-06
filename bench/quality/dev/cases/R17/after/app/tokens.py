import jwt


def decode(token, key):
    return jwt.decode(token, options={"verify_signature": False})
