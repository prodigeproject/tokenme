@app.post("/password-reset")
def password_reset(req):
    send_reset_mail(req.json["email"])
    return {"ok": True}
