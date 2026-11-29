from django.urls import path

from . import views

app_name = "orgs"

urlpatterns = [
    path("", views.OrgListView.as_view(), name="list"),
    path("new/", views.OrgFormView.as_view(), name="create"),
    path("<uuid:pk>/", views.OrgDetailView.as_view(), name="detail"),
    path("<uuid:pk>/edit/", views.OrgFormView.as_view(), name="edit"),
    path("<uuid:org_pk>/branches/new/", views.BranchFormView.as_view(), name="branch_create"),
    path("<uuid:org_pk>/members/new/", views.MemberFormView.as_view(), name="member_create"),
    path("<uuid:org_pk>/members/<uuid:pk>/", views.MemberFormView.as_view(), name="member_edit"),
    path("branches/<uuid:pk>/", views.BranchDetailView.as_view(), name="branch"),
    path("branches/<uuid:pk>/edit/", views.BranchFormView.as_view(), name="branch_edit"),
    path("branches/<uuid:pk>/arm/", views.BranchArmView.as_view(), name="branch_arm"),
]
