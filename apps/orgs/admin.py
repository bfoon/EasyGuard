from django.contrib import admin

from .models import Branch, Membership, Organization


class BranchInline(admin.TabularInline):
    model = Branch
    extra = 0
    fields = ("name", "code", "region", "latitude", "longitude", "arm_state", "is_active")


@admin.register(Organization)
class OrganizationAdmin(admin.ModelAdmin):
    list_display = ("name", "sector", "contact_phone", "is_active")
    search_fields = ("name",)
    inlines = [BranchInline]


@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    list_display = ("name", "organization", "region", "arm_state", "is_active")
    list_filter = ("region", "arm_state", "organization")


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "organization", "role", "is_on_call", "can_dispatch_authorities", "is_active")
    list_filter = ("role", "organization")
    filter_horizontal = ("branches",)
