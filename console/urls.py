"""Las rutas de la consola. ``/v1``, ``/health`` y ``/metrics`` son del plano de datos."""

from django.urls import path

from console import views

urlpatterns = [
    path("", views.home),
    path("login/", views.login),
    path("logout/", views.logout),
    path("setup/", views.setup),
    path("providers/", views.providers),
    path("aliases/", views.aliases),
    path("keys/", views.keys),
    path("usage/", views.usage),
    path("tokens/", views.tokens),
    path("kds/0.2.1/<path:path>", views.kds),
    # Con el papel ``console`` solo: con el plano de datos, las responde él.
    path("health/live", views.live),
    path("health/ready", views.ready),
]
