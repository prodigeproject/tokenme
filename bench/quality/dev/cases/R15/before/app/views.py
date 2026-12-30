def delete_project(request, pid):
    authorize(request.user, "project:delete", pid)
    Project.objects.filter(id=pid).delete()
    return ok()
