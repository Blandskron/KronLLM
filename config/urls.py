"""Las rutas del plano de control: la consola y la API de administración (``/api/v1``)."""

from api.urls import urlpatterns as api
from console.urls import urlpatterns as console

urlpatterns = [*api, *console]
