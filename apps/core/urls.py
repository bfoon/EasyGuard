from django.urls import path

from . import views

app_name = "core"

urlpatterns = [
    path("", views.DashboardView.as_view(), name="dashboard"),
    path("api/map/", views.MapDataView.as_view(), name="map_data"),
    path("audit/", views.AuditView.as_view(), name="audit"),
    path("health/", views.HealthView.as_view(), name="health"),
]
