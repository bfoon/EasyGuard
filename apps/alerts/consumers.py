from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from .realtime import PLATFORM_GROUP, user_group


class AlertConsumer(AsyncJsonWebsocketConsumer):
    """One socket per browser tab. Joins the user's personal group, the
    groups of every organization they monitor and, for staff, the platform.
    Branch-restricted members only receive events for their branches."""

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return
        self.groups_joined, self.scope_map = await self._groups(user)
        for g in self.groups_joined:
            await self.channel_layer.group_add(g, self.channel_name)
        await self.accept()
        await self.send_json({"event": "hello", "groups": len(self.groups_joined)})

    async def disconnect(self, code):
        for g in getattr(self, "groups_joined", []):
            await self.channel_layer.group_discard(g, self.channel_name)

    async def receive_json(self, content, **kwargs):
        if content.get("type") == "ping":
            await self.send_json({"event": "pong"})

    def _allowed(self, payload):
        if self.scope_map is None:  # platform staff
            return True
        branch_id = None
        org_id = None
        if "incident" in payload and payload["incident"]:
            branch_id = payload["incident"].get("branch_id")
            org_id = payload["incident"].get("organization_id")
        elif "branch" in payload:
            branch_id = payload["branch"].get("id")
        elif "device" in payload:
            branch_id = payload["device"].get("branch_id")
        if payload.get("event") == "notification":
            return True  # personal notifications were already targeted
        if branch_id is None:
            return True
        for oid, branches in self.scope_map.items():
            if org_id and oid != org_id:
                continue
            if branches is None or branch_id in branches:
                return True
        return False

    async def eg_event(self, message):
        payload = message["payload"]
        if self._allowed(payload):
            await self.send_json(payload)

    @database_sync_to_async
    def _groups(self, user):
        from apps.core.permissions import is_platform_staff
        from apps.orgs.models import Membership

        groups = [user_group(user.id)]
        if is_platform_staff(user):
            groups.append(PLATFORM_GROUP)
            return groups, None
        scope = {}
        for m in Membership.objects.filter(user=user, is_active=True).select_related("organization") \
                .prefetch_related("branches"):
            groups.append(m.organization.group_name)
            ids = {str(b) for b in m.branches.values_list("id", flat=True)}
            scope[str(m.organization_id)] = ids or None
        return groups, scope
