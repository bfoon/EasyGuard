from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from apps.accounts.models import log_security
from apps.core.permissions import (StaffRequiredMixin, accessible_orgs, can_arm, can_manage_members,
                                   can_view_branch, is_platform_staff, require)
from apps.core.utils import in_gambia, p_bool, p_decimal, p_str, p_time, p_uuids

from .models import Branch, Membership, Organization


class OrgListView(LoginRequiredMixin, View):
    def get(self, request):
        from apps.alerts.models import Incident

        orgs = accessible_orgs(request.user).annotate(
            n_branches=Count("branches", distinct=True),
            n_devices=Count("branches__devices", distinct=True),
            n_active=Count("incidents", filter=Q(incidents__status__in=Incident.ACTIVE_STATUSES), distinct=True),
        )
        return render(request, "orgs/org_list.html", {"orgs": orgs})


class OrgFormView(StaffRequiredMixin, View):
    FIELDS = ("name", "sector", "contact_name", "contact_email", "contact_phone", "address")

    def get(self, request, pk=None):
        org = get_object_or_404(Organization, pk=pk) if pk else None
        return render(request, "orgs/org_form.html", {"org": org})

    def post(self, request, pk=None):
        org = get_object_or_404(Organization, pk=pk) if pk else Organization()
        for f in self.FIELDS:
            setattr(org, f, p_str(request.POST, f))
        org.is_active = p_bool(request.POST, "is_active") if pk else True
        if not org.name:
            messages.error(request, "Name is required.")
            return render(request, "orgs/org_form.html", {"org": org})
        org.save()
        log_security(request, "config_change", f"organization saved: {org.name}")
        messages.success(request, f"{org.name} saved.")
        return redirect("orgs:detail", pk=org.pk)


class OrgDetailView(LoginRequiredMixin, View):
    def get(self, request, pk):
        org = get_object_or_404(Organization, pk=pk)
        require(accessible_orgs(request.user).filter(pk=org.pk).exists())
        from apps.alerts.models import Incident
        from apps.core.permissions import accessible_branches

        branches = accessible_branches(request.user).filter(organization=org).annotate(
            n_devices=Count("devices", distinct=True),
            n_active=Count("incidents", filter=Q(incidents__status__in=Incident.ACTIVE_STATUSES), distinct=True),
        )
        members = org.memberships.select_related("user", "user__profile").prefetch_related("branches")
        return render(request, "orgs/org_detail.html", {
            "org": org, "branches": branches, "members": members,
            "can_manage_members": can_manage_members(request.user, org),
            "recent": Incident.objects.filter(organization=org, branch__in=branches)[:10],
        })


class BranchFormView(StaffRequiredMixin, View):
    TEXT = ("name", "code", "region", "address", "landmark", "contact_name", "contact_phone", "guard_phone")

    def get(self, request, org_pk=None, pk=None):
        branch = get_object_or_404(Branch, pk=pk) if pk else None
        org = branch.organization if branch else get_object_or_404(Organization, pk=org_pk)
        return render(request, "orgs/branch_form.html", {"org": org, "branch": branch, "regions": Branch.REGIONS})

    def post(self, request, org_pk=None, pk=None):
        branch = get_object_or_404(Branch, pk=pk) if pk else Branch(organization=get_object_or_404(Organization, pk=org_pk))
        for f in self.TEXT:
            setattr(branch, f, p_str(request.POST, f))
        branch.latitude = p_decimal(request.POST, "latitude")
        branch.longitude = p_decimal(request.POST, "longitude")
        for f in ("opens_at", "closes_at", "auto_arm_at", "auto_disarm_at"):
            setattr(branch, f, p_time(request.POST, f))
        branch.guard_on_site = p_bool(request.POST, "guard_on_site")
        branch.is_active = p_bool(request.POST, "is_active") if pk else True
        ctx = {"org": branch.organization, "branch": branch, "regions": Branch.REGIONS}
        if not branch.name:
            messages.error(request, "Branch name is required.")
            return render(request, "orgs/branch_form.html", ctx)
        if not in_gambia(branch.latitude, branch.longitude):
            messages.error(request, "That location is outside The Gambia. Pick the point on the map.")
            return render(request, "orgs/branch_form.html", ctx)
        branch.save()
        log_security(request, "config_change", f"branch saved: {branch}")
        messages.success(request, f"Branch {branch.name} saved.")
        return redirect("orgs:branch", pk=branch.pk)


class BranchDetailView(LoginRequiredMixin, View):
    def get(self, request, pk):
        branch = get_object_or_404(Branch.objects.select_related("organization"), pk=pk)
        require(can_view_branch(request.user, branch))
        from apps.alerts.engine import suggested_authorities  # noqa: F401
        from apps.alerts.models import Authority, Incident

        devices = branch.devices.all()
        authorities = []
        for a in Authority.objects.filter(Q(organization__isnull=True) | Q(organization=branch.organization),
                                          is_active=True):
            d = a.distance_to(branch.latitude, branch.longitude)
            authorities.append((a, d))
        authorities.sort(key=lambda r: (r[1] is None, r[1] or 0))
        return render(request, "orgs/branch_detail.html", {
            "branch": branch, "devices": devices, "authorities": authorities[:8],
            "incidents": Incident.objects.filter(branch=branch)[:15],
            "can_arm": can_arm(request.user, branch),
            "arm_states": Branch.ARM_STATES,
        })


class BranchArmView(LoginRequiredMixin, View):
    def post(self, request, pk):
        branch = get_object_or_404(Branch, pk=pk)
        require(can_arm(request.user, branch))
        state = request.POST.get("state")
        if state not in dict(Branch.ARM_STATES):
            messages.error(request, "Unknown arm state.")
            return redirect("orgs:branch", pk=pk)
        from apps.devices.services import set_branch_arm_state

        results = set_branch_arm_state(branch, state, user=request.user)
        log_security(request, "device_command", f"{branch}: {state}")
        failed = [r for r in results if not r[1]]
        if failed:
            messages.warning(request, f"Branch set to {branch.get_arm_state_display()}, but {len(failed)} hub(s) "
                                      f"did not accept the command: {failed[0][2]}")
        else:
            messages.success(request, f"{branch.name} is now {branch.get_arm_state_display()}.")
        nxt = request.POST.get("next", "")
        if nxt.startswith("/") and not nxt.startswith("//"):
            return redirect(nxt)
        return redirect("orgs:branch", pk=pk)


class MemberFormView(LoginRequiredMixin, View):
    """Staff manage all access. Owners may add responders/viewers to their
    own business, but cannot grant dispatch or arming rights."""

    def _ctx(self, org, member=None):
        return {"org": org, "member": member, "roles": Membership.ROLES, "branches": org.branches.all(),
                "is_staff_operator": is_platform_staff(self.request.user)}

    def get(self, request, org_pk, pk=None):
        org = get_object_or_404(Organization, pk=org_pk)
        require(can_manage_members(request.user, org))
        member = get_object_or_404(Membership, pk=pk, organization=org) if pk else None
        return render(request, "orgs/member_form.html", self._ctx(org, member))

    def post(self, request, org_pk, pk=None):
        org = get_object_or_404(Organization, pk=org_pk)
        require(can_manage_members(request.user, org))
        staff = is_platform_staff(request.user)
        User = get_user_model()

        if request.POST.get("action") == "remove" and pk:
            m = get_object_or_404(Membership, pk=pk, organization=org)
            require(staff or m.role != Membership.OWNER)
            log_security(request, "access_change", f"removed {m.user} from {org}")
            m.delete()
            messages.success(request, "Access removed.")
            return redirect("orgs:detail", pk=org.pk)

        if pk:
            member = get_object_or_404(Membership, pk=pk, organization=org)
            user = member.user
        else:
            username = p_str(request.POST, "username", 150)
            email = p_str(request.POST, "email", 254)
            if not username:
                messages.error(request, "Username is required.")
                return render(request, "orgs/member_form.html", self._ctx(org))
            user = User.objects.filter(username=username).first()
            if user is None:
                password = request.POST.get("password", "")
                if len(password) < 10:
                    messages.error(request, "New users need a password of at least 10 characters.")
                    return render(request, "orgs/member_form.html", self._ctx(org))
                user = User.objects.create_user(username=username, email=email, password=password,
                                                first_name=p_str(request.POST, "first_name", 150),
                                                last_name=p_str(request.POST, "last_name", 150))
            member = Membership.objects.filter(user=user, organization=org).first() or Membership(user=user,
                                                                                                organization=org)
        phone = p_str(request.POST, "phone", 40)
        if phone:
            user.profile.phone = phone
            user.profile.save(update_fields=["phone"])

        role = request.POST.get("role", Membership.RESPONDER)
        if role not in dict(Membership.ROLES):
            role = Membership.RESPONDER
        if not staff and role in (Membership.OWNER, Membership.MANAGER):
            role = Membership.RESPONDER
        member.role = role
        member.is_on_call = p_bool(request.POST, "is_on_call")
        member.is_active = p_bool(request.POST, "is_active") if pk else True
        if staff:
            member.can_dispatch_authorities = p_bool(request.POST, "can_dispatch_authorities")
            member.can_arm_disarm = p_bool(request.POST, "can_arm_disarm")
        member.save()
        ids = p_uuids(request.POST, "branches")
        member.branches.set(org.branches.filter(id__in=ids))
        log_security(request, "access_change", f"{user} -> {org} as {role}")
        messages.success(request, f"Access saved for {user.get_username()}.")
        return redirect("orgs:detail", pk=org.pk)
