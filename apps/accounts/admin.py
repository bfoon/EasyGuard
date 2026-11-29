from django.contrib import admin

from .models import Profile, SecurityEvent


@admin.register(Profile)
class ProfileAdmin(admin.ModelAdmin):
    list_display = ("user", "phone", "is_platform_staff", "totp_enabled", "last_seen_at")
    list_filter = ("is_platform_staff", "totp_enabled")
    search_fields = ("user__username", "user__email", "phone")
    exclude = ("totp_secret",)


@admin.register(SecurityEvent)
class SecurityEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "kind", "username", "ip_address", "detail")
    list_filter = ("kind",)
    search_fields = ("username", "detail", "ip_address")

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
