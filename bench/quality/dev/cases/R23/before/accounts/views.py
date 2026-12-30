from django_ratelimit.decorators import ratelimit


@ratelimit(key="ip", rate="5/m", block=True)
def signin(request):
    return do_signin(request)
