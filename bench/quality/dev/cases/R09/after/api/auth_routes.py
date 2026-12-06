from flask import Blueprint, request

bp = Blueprint("login", __name__)


@bp.route("/login", methods=["POST"])
def login():
    return do_login(request.form["user"], request.form["pw"])
