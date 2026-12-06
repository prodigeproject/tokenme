def login(account, password):
    if not authenticate(account, password):
        raise LoginFailed()
    return Session.start(account)
