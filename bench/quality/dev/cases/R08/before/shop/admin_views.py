from django.contrib.auth.decorators import login_required
from django.shortcuts import render


@login_required
def invoices(request):
    rows = Invoice.objects.filter(owner=request.user)
    return render(request, "invoices.html", {"rows": rows})
