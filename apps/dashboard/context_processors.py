import time
from django.conf import settings
from apps.tenants.models import Tenant, ActionApprovalRequest
from apps.verification.models import Verification

_REVIEW_COUNT_CACHE = {}  # {tenant_id: (count, timestamp)}
_APPROVAL_COUNT_CACHE = {}  # {tenant_id: (count, timestamp)}
_TENANTS_CACHE = ([], 0)  # (all_tenants, timestamp)

def global_context(request):
    """
    Ultra-fast cached context processor: supplies active tenant, pending review count,
    and public customer/admin base URLs.
    """
    public_url = getattr(settings, 'PUBLIC_WEB_URL', 'https://nizhalcommunity.in').rstrip('/')
    admin_url = getattr(settings, 'ADMIN_WEB_URL', 'https://admin.nizhalcommunity.in').rstrip('/')

    base_ctx = {
        'PUBLIC_WEB_URL': public_url,
        'ADMIN_WEB_URL': admin_url,
    }

    if not request.path.startswith('/dashboard/') or not getattr(request, 'user', None) or not request.user.is_authenticated:
        base_ctx.update({
            'all_tenants': [],
            'current_tenant': None,
            'pending_reviews_count': 0,
            'pending_approvals_count': 0,
        })
        return base_ctx

    try:
        now = time.monotonic()
        global _TENANTS_CACHE, _REVIEW_COUNT_CACHE, _APPROVAL_COUNT_CACHE

        # 1. Tenant lookup with 120s cache
        tenants_list, tenants_time = _TENANTS_CACHE
        if now - tenants_time > 120 or not tenants_list:
            tenants_list = list(Tenant.objects.filter(is_active=True))
            _TENANTS_CACHE = (tenants_list, now)
        all_tenants = tenants_list

        current_tenant = getattr(request, '_current_tenant', None)
        if not current_tenant:
            tenant_id = request.session.get('active_tenant_id')
            if tenant_id:
                for t in all_tenants:
                    if t.id == tenant_id:
                        current_tenant = t
                        break
            if not current_tenant and all_tenants:
                current_tenant = all_tenants[0]
            request._current_tenant = current_tenant

        # 2. Pending review count with 30s cache
        pending_reviews_count = 0
        if current_tenant:
            t_id = current_tenant.id
            cached_count, count_time = _REVIEW_COUNT_CACHE.get(t_id, (None, 0))
            if cached_count is not None and (now - count_time < 30):
                pending_reviews_count = cached_count
            else:
                pending_reviews_count = Verification.objects.filter(
                    order__registration__event__tenant=current_tenant,
                    decision='MANUAL_REVIEW'
                ).count()
                _REVIEW_COUNT_CACHE[t_id] = (pending_reviews_count, now)

        # 3. User Role & Access Rule Info
        user_role = None
        user_role_info = {}
        is_role_admin = False
        is_role_editor = False
        is_role_limited = False

        if request.user.is_authenticated:
            from apps.dashboard.permissions import (
                get_user_role, user_has_role, ROLE_ADMIN, ROLE_EDITOR, ROLE_LIMITED, ROLE_INFO
            )
            user_role = get_user_role(request.user, current_tenant)
            user_role_info = ROLE_INFO.get(user_role, {})
            is_role_admin = user_has_role(request.user, ROLE_ADMIN, current_tenant)
            is_role_editor = user_has_role(request.user, ROLE_EDITOR, current_tenant)
            is_role_limited = user_has_role(request.user, ROLE_LIMITED, current_tenant)

        # 4. Pending approvals count for Admin
        pending_approvals_count = 0
        if is_role_admin and current_tenant:
            t_id = current_tenant.id
            cached_app_count, app_time = _APPROVAL_COUNT_CACHE.get(t_id, (None, 0))
            if cached_app_count is not None and (now - app_time < 15):
                pending_approvals_count = cached_app_count
            else:
                pending_approvals_count = ActionApprovalRequest.objects.filter(tenant=current_tenant).count()
                _APPROVAL_COUNT_CACHE[t_id] = (pending_approvals_count, now)

        base_ctx.update({
            'all_tenants': all_tenants,
            'current_tenant': current_tenant,
            'pending_reviews_count': pending_reviews_count,
            'pending_approvals_count': pending_approvals_count,
            'user_role': user_role if is_role_admin else None,
            'user_role_info': user_role_info if is_role_admin else {},
            'user_role_name': user_role_info.get('name', '') if is_role_admin else '',
            'user_role_short': user_role_info.get('short_name', '') if is_role_admin else '',
            'is_role_admin': is_role_admin,
            'is_role_editor': is_role_editor,
            'is_role_limited': is_role_limited,
        })
        return base_ctx
    except Exception:
        base_ctx.update({
            'all_tenants': [],
            'current_tenant': None,
            'pending_reviews_count': 0,
        })
        return base_ctx

