def purge(request):
    if request.user.is_superuser:
        Cache.purge_all()
    return ok()
