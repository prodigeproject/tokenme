from django_ratelimit.decorators import ratelimit


def signin(request):
    return do_signin(request)
