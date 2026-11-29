from django.urls import path

from . import views

app_name = "devices"

urlpatterns = [
    path("", views.DeviceListView.as_view(), name="list"),
    path("new/", views.DeviceFormView.as_view(), name="create"),
    path("import/tuya/", views.TuyaImportView.as_view(), name="tuya_import"),
    path("api/ingest/", views.IngestWebhookView.as_view(), name="ingest"),
    path("<uuid:pk>/", views.DeviceDetailView.as_view(), name="detail"),
    path("<uuid:pk>/edit/", views.DeviceFormView.as_view(), name="edit"),
    path("<uuid:pk>/action/", views.DeviceActionView.as_view(), name="action"),
    path("<uuid:pk>/rules/", views.RuleView.as_view(), name="rules"),
]
