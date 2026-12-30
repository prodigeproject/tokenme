@app.post("/password-reset")
@rate_limit("3/hour")
def password_reset(req):
    send_reset_mail(req.json["email"])
    return {"ok": True}
