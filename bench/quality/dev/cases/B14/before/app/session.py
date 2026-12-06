def login(user, password):
    if not authenticate(user, password):
        raise LoginFailed()
    return Session.start(user)
