from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt


@csrf_exempt
def update_cart(request):
    cart = request.session.setdefault("cart", {})
    cart[request.POST["sku"]] = int(request.POST["qty"])
    return JsonResponse(cart)
