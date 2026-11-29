"""Access rules.

* Platform staff (our operators) see every client and are the only ones
  who can configure devices, rules, policies and authorities.
* Business members see only their organization (optionally limited to
  some branches). Owners/managers/responders can respond to alarms;
  dispatching authorities needs owner/manager or an explicit grant.
"""
from django.core.exceptions import PermissionDenied
from django.db.models import Q


def is_platform_staff(user):
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    profile = getattr(user, "profile", None)
    return bool(profile and profile.is_platform_staff)


def memberships(user):
    from apps.orgs.models import Membership

    return Membership.objects.filter(user=user, is_active=True, organization__is_active=True) \
        .select_related("organization").prefetch_related("branches")


def membership_for(user, org):
    from apps.orgs.models import Membership

    return Membership.objects.filter(user=user, organization=org, is_active=True).prefetch_related("branches").first()


def accessible_orgs(user):
    from apps.orgs.models import Organization

    if is_platform_staff(user):
        return Organization.objects.all()
    return Organization.objects.filter(memberships__user=user, memberships__is_active=True, is_active=True).distinct()


def accessible_branches(user):
    from apps.orgs.models import Branch

    if is_platform_staff(user):
        return Branch.objects.select_related("organization")
    q = Q()
    for m in memberships(user):
        ids = list(m.branches.values_list("id", flat=True))
        q |= Q(organization=m.organization, id__in=ids) if ids else Q(organization=m.organization)
    if not q:
        return Branch.objects.none()
    return Branch.objects.filter(q).select_related("organization")


def can_view_branch(user, branch):
    if is_platform_staff(user):
        return True
    m = membership_for(user, branch.organization)
    return bool(m and m.covers_branch(branch))


def can_respond(user, incident):
    if is_platform_staff(user):
        return True
    m = membership_for(user, incident.organization)
    return bool(m and m.can_respond and m.covers_branch(incident.branch))


def can_dispatch(user, incident):
    if is_platform_staff(user):
        return True
    m = membership_for(user, incident.organization)
    return bool(m and m.may_dispatch and m.covers_branch(incident.branch))


def can_arm(user, branch):
    if is_platform_staff(user):
        return True
    m = membership_for(user, branch.organization)
    return bool(m and m.can_arm_disarm and m.covers_branch(branch))


def can_manage_members(user, org):
    if is_platform_staff(user):
        return True
    m = membership_for(user, org)
    return bool(m and m.role == m.OWNER)


def require(condition):
    if not condition:
        raise PermissionDenied


class StaffRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(request.get_full_path())
        if not is_platform_staff(request.user):
            raise PermissionDenied("Platform operators only")
        return super().dispatch(request, *args, **kwargs)
