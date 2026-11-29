from django.urls import path

from . import views

app_name = "accounts"

urlpatterns = [
    path("login/", views.LoginView.as_view(), name="login"),
    path("login/verify/", views.TwoFactorVerifyView.as_view(), name="2fa_verify"),
    path("logout/", views.LogoutView.as_view(), name="logout"),
    path("profile/", views.ProfileView.as_view(), name="profile"),
    path("security/2fa/", views.TwoFactorSetupView.as_view(), name="2fa_setup"),
]
