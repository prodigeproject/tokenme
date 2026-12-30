from flask import Blueprint, request

bp = Blueprint("login", __name__)


@bp.route("/login", methods=["POST"])
@limiter.limit("5 per minute")
def login():
    return do_login(request.form["user"], request.form["pw"])
