from functools import wraps
from django.shortcuts import redirect
from django.contrib import messages
from apps.tenants.models import UserTenantRole

# ==============================================================================
# Role Constants & Metadata
# ==============================================================================
# Type 1: Limited Access - Can only view all, approve payments, and scan QR tickets
ROLE_LIMITED = 'LIMITED'

# Type 2: Editor - Type 1 + create/edit forms & contents, new form, add/edit memories
ROLE_EDITOR = 'EDITOR'

# Type 3: Full Control - Type 1 & 2 + user account management & system administration
ROLE_ADMIN = 'ADMIN'

ROLE_HIERARCHY = {
    ROLE_LIMITED: 1,
    ROLE_EDITOR: 2,
    ROLE_ADMIN: 3,
}

ROLE_INFO = {
    ROLE_LIMITED: {
        'type_code': 'type_1',
        'type_num': 1,
        'name': 'Type 1: Limited Access',
        'short_name': 'Type 1 (Limited)',
        'badge_bg': 'bg-[#f1f3f4]',
        'badge_text': 'text-[#3c4043]',
        'badge_border': 'border-[#dadce0]',
        'description': 'Can view all records, approve/reject payments, and scan QR tickets only.',
    },
    ROLE_EDITOR: {
        'type_code': 'type_2',
        'type_num': 2,
        'name': 'Type 2: Editor',
        'short_name': 'Type 2 (Editor)',
        'badge_bg': 'bg-[#fef7e0]',
        'badge_text': 'text-[#b06000]',
        'badge_border': 'border-[#f9ab00]/50',
        'description': 'Type 1 privileges + create/edit form contents, create new forms, and add/edit scrapbook memories.',
    },
    ROLE_ADMIN: {
        'type_code': 'type_3',
        'type_num': 3,
        'name': 'Type 3: Full Control (Admin)',
        'short_name': 'Type 3 (Admin)',
        'badge_bg': 'bg-[#e8f0fe]',
        'badge_text': 'text-[#1a73e8]',
        'badge_border': 'border-[#d2e3fc]',
        'description': 'Full control over all dashboard resources plus staff account management.',
    },
}


def get_user_role(user, tenant=None) -> str:
    """
    Returns the normalized role ('ADMIN', 'EDITOR', 'LIMITED') for the user.
    Django superusers always evaluate to 'ADMIN'.
    """
    if not user or not user.is_authenticated:
        return None
    if user.is_superuser:
        return ROLE_ADMIN

    role_obj = None
    if tenant:
        role_obj = UserTenantRole.objects.filter(user=user, tenant=tenant).first()
    if not role_obj:
        role_obj = UserTenantRole.objects.filter(user=user).first()

    if role_obj:
        raw_role = (role_obj.role or '').upper()
        if raw_role in (ROLE_ADMIN, 'OWNER'):
            return ROLE_ADMIN
        elif raw_role in (ROLE_EDITOR, 'MANAGER', 'MEMBER'):
            return ROLE_EDITOR
        elif raw_role in (ROLE_LIMITED, 'REVIEWER', 'STAFF'):
            return ROLE_LIMITED
        return ROLE_LIMITED

    # If the user is staff with no explicit tenant role, fallback to Type 1 (Limited)
    return ROLE_LIMITED if user.is_staff else None


def user_has_role(user, min_role: str, tenant=None) -> bool:
    """
    Checks if a user holds at least the required role in the hierarchy.
    LIMITED (1) <= EDITOR (2) <= ADMIN (3).
    """
    role = get_user_role(user, tenant)
    if not role:
        return False
    return ROLE_HIERARCHY.get(role, 0) >= ROLE_HIERARCHY.get(min_role, 99)


def role_required(min_role: str, redirect_url='dashboard-overview'):
    """
    Decorator for views requiring at least min_role.
    """
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped_view(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect('login')

            from apps.dashboard.views.overview import get_current_tenant
            tenant = get_current_tenant(request)

            if not user_has_role(request.user, min_role, tenant):
                req_info = ROLE_INFO.get(min_role, {}).get('name', min_role)
                user_role_str = get_user_role(request.user, tenant)
                cur_info = ROLE_INFO.get(user_role_str, {}).get('name', 'Unknown')
                messages.error(
                    request,
                    f"Access Denied: Your account role ({cur_info}) does not have permission to access this page or action. Requires {req_info}."
                )
                return redirect(redirect_url)

            return view_func(request, *args, **kwargs)
        return _wrapped_view
    return decorator


def admin_required(view_func):
    """Requires Type 3: Full Control / Admin."""
    return role_required(ROLE_ADMIN)(view_func)


def editor_required(view_func):
    """Requires Type 2: Editor (or Type 3: Admin)."""
    return role_required(ROLE_EDITOR)(view_func)


def limited_required(view_func):
    """Requires at least Type 1: Limited Access."""
    return role_required(ROLE_LIMITED)(view_func)
