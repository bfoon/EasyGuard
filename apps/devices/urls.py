from django.urls import path

from . import views, views_tuya

app_name = "devices"

urlpatterns = [
    path("", views.DeviceListView.as_view(), name="list"),
    path("new/", views.DeviceFormView.as_view(), name="create"),
    path("import/tuya/", views.TuyaImportView.as_view(), name="tuya_import"),
    path("tuya/", views_tuya.TuyaSettingsView.as_view(), name="tuya"),
    path("tuya/status/", views_tuya.TuyaStatusView.as_view(), name="tuya_status"),
    path("tuya/check/", views_tuya.TuyaCheckView.as_view(), name="tuya_check"),
    path("tuya/try/", views_tuya.TuyaTryView.as_view(), name="tuya_try"),
    path("tuya/action/", views_tuya.TuyaActionView.as_view(), name="tuya_action"),
    path("tuya/new/", views_tuya.TuyaAccountFormView.as_view(), name="tuya_new"),
    path("tuya/<uuid:pk>/", views_tuya.TuyaAccountFormView.as_view(), name="tuya_edit"),
    path("api/ingest/", views.IngestWebhookView.as_view(), name="ingest"),
    path("<uuid:pk>/", views.DeviceDetailView.as_view(), name="detail"),
    path("<uuid:pk>/edit/", views.DeviceFormView.as_view(), name="edit"),
    path("<uuid:pk>/action/", views.DeviceActionView.as_view(), name="action"),
    path("<uuid:pk>/rules/", views.RuleView.as_view(), name="rules"),
]
