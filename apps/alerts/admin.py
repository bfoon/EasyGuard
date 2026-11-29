from django.contrib import admin

from .models import (Authority, AuthorityDispatch, EscalationPolicy, EscalationStep, Incident,
                     IncidentEvent, Notification)


class StepInline(admin.StackedInline):
    model = EscalationStep
    extra = 0
    filter_horizontal = ("authorities",)


@admin.register(EscalationPolicy)
class PolicyAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "is_default", "require_two_person_cancel")
    inlines = [StepInline]


@admin.register(Authority)
class AuthorityAdmin(admin.ModelAdmin):
    list_display = ("name", "kind", "phone", "sms_number", "email", "organization", "is_active")
    list_filter = ("kind", "is_active")


class EventInline(admin.TabularInline):
    model = IncidentEvent
    extra = 0
    can_delete = False
    readonly_fields = ("seq", "kind", "actor_label", "message", "created_at", "hash")
    fields = readonly_fields

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Incident)
class IncidentAdmin(admin.ModelAdmin):
    list_display = ("ref", "title", "organization", "branch", "severity", "status", "opened_at", "is_drill")
    list_filter = ("status", "severity", "alert_type", "is_drill", "organization")
    search_fields = ("ref", "title")
    inlines = [EventInline]


admin.site.register(AuthorityDispatch)
admin.site.register(Notification)
