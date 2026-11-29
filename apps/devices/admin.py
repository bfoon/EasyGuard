from django.contrib import admin

from .models import Device, DeviceCommand, DeviceEvent, TriggerRule


class RuleInline(admin.TabularInline):
    model = TriggerRule
    extra = 0
    fields = ("name", "dp_code", "operator", "value", "alert_type", "severity", "schedule", "policy", "is_active")


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ("name", "branch", "category", "tuya_device_id", "online", "battery", "last_seen", "is_simulated")
    list_filter = ("category", "online", "is_simulated", "branch__organization")
    search_fields = ("name", "tuya_device_id", "zone")
    inlines = [RuleInline]


@admin.register(DeviceEvent)
class DeviceEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "device", "source", "changes")
    list_filter = ("source",)


@admin.register(DeviceCommand)
class DeviceCommandAdmin(admin.ModelAdmin):
    list_display = ("created_at", "device", "user", "code", "value", "success")
