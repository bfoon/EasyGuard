from django.urls import path

from . import views

app_name = "alerts"

urlpatterns = [
    path("incidents/", views.IncidentListView.as_view(), name="incidents"),
    path("incidents/<uuid:pk>/", views.IncidentDetailView.as_view(), name="incident"),
    path("incidents/<uuid:pk>/action/", views.IncidentActionView.as_view(), name="incident_action"),
    path("panic/", views.PanicView.as_view(), name="panic"),
    path("notifications/", views.NotificationListView.as_view(), name="notifications"),
    path("notifications/feed/", views.NotificationFeedView.as_view(), name="notification_feed"),
    path("authorities/", views.AuthorityListView.as_view(), name="authorities"),
    path("authorities/new/", views.AuthorityFormView.as_view(), name="authority_create"),
    path("authorities/<uuid:pk>/", views.AuthorityFormView.as_view(), name="authority_edit"),
    path("policies/", views.PolicyListView.as_view(), name="policies"),
    path("policies/new/", views.PolicyFormView.as_view(), name="policy_create"),
    path("policies/<uuid:pk>/", views.PolicyFormView.as_view(), name="policy_edit"),
]
