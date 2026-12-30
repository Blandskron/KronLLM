"""Las rutas de la API de administración, bajo ``/api/v1``."""

from django.urls import path

from api import views

ORG = "api/v1/organizations/<slug:slug>"

urlpatterns = [
    path("api/v1/organizations", views.organizations),
    path(f"{ORG}/providers", views.providers),
    path(f"{ORG}/providers/<str:name>", views.provider),
    path(f"{ORG}/providers/<str:name>/check", views.check),
    path(f"{ORG}/aliases", views.aliases),
    path(f"{ORG}/aliases/<str:name>", views.alias),
    path(f"{ORG}/keys", views.keys),
    path(f"{ORG}/keys/<str:identifier>/revoke", views.revoke),
    path(f"{ORG}/usage", views.usage),
    path(f"{ORG}/audit", views.organization_audit),
    path("api/v1/audit", views.instance_audit),
]
