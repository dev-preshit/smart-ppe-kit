from django.contrib import admin
from django.urls import include, path, re_path

from core import views

urlpatterns = [
    path("uplink", views.uplink),                      # the hub posts here (firmware/hub/src/hub_uplink.h)
    path("api/", include("core.urls")),
    path("django-admin/", admin.site.urls),            # backup user admin (Django's own)
    re_path(r"^(?P<path>.*)$", views.frontend),        # React app
]
