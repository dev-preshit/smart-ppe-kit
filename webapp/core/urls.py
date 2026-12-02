from django.urls import path

from . import views

urlpatterns = [
    path("me", views.me),
    path("login", views.do_login),
    path("logout", views.do_logout),
    path("overview", views.overview),
    path("kits", views.kits),
    path("kits/<int:vest_id>", views.kit_detail),
    path("kits/<int:vest_id>/edit", views.kit_edit),
    path("kits/<int:vest_id>/token", views.kit_token),
    path("nodes", views.nodes),
    path("alerts", views.alerts),
    path("alerts/<int:alert_id>/ack", views.alert_ack),
    path("workers", views.workers),
    path("workers/<int:worker_id>", views.worker_detail),
    path("workers/<int:worker_id>/edit", views.worker_edit),
    path("assignments", views.assignments),
    path("assign", views.do_assign),
    path("return", views.do_return),
    path("points", views.points),
    path("points/<int:point_id>/decide", views.point_decide),
    path("report", views.report),
    path("settings", views.rule_settings),
    path("users", views.users),
    path("users/<int:user_id>/edit", views.user_edit),
    path("audit", views.audit_log),
]
