def make_admin():
    u = User(role="admin")
    authorize(u, "project:create", 1)
    return u
