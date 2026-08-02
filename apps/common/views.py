from django.contrib.auth.decorators import login_required
from django.db import connection
from django.db.utils import DatabaseError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render


@login_required
def home(request: HttpRequest) -> HttpResponse:
    """Render the initial project landing page."""
    return render(
        request,
        "home.html",
        {
            "future_areas": [
                "Alertas automáticas de vencimiento",
                "Devoluciones comerciales completas",
                "Reportes operativos consolidados",
            ]
        },
    )


def health(request: HttpRequest) -> JsonResponse:
    """Report application and database readiness without exposing internals."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except DatabaseError:
        return JsonResponse(
            {"status": "error", "database": "unavailable"},
            status=503,
        )

    return JsonResponse({"status": "ok", "database": "ok"})
