def delete_project(request, pid):
    Project.objects.filter(id=pid).delete()
    return ok()
