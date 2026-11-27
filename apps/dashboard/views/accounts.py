from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction

from apps.tenants.models import Tenant, UserTenantRole
from apps.dashboard.views.overview import get_current_tenant
from apps.dashboard.permissions import (
    admin_required, get_user_role,
    ROLE_LIMITED, ROLE_EDITOR, ROLE_ADMIN, ROLE_INFO
)
from apps.audit.services import log_audit_event


@login_required(login_url='login')
@admin_required
def accounts_list_view(request):
    """
    Displays all team/staff accounts with their assigned Access Rules:
    - Limited Access (View all, Payments & QR Scanner only)
    - Partial Access (Limited + Forms & Event creation)
    - Full Access (Complete control + Accounts Management)
    """
    tenant = get_current_tenant(request)
    users_qs = User.objects.all().order_by('-date_joined')

    accounts_data = []
    limited_count = 0
    partial_count = 0
    full_count = 0

    for u in users_qs:
        role = get_user_role(u, tenant)
        info = ROLE_INFO.get(role, ROLE_INFO[ROLE_LIMITED])
        if role == ROLE_ADMIN:
            full_count += 1
        elif role == ROLE_EDITOR:
            partial_count += 1
        else:
            limited_count += 1

        accounts_data.append({
            'user': u,
            'role': role,
            'role_info': info,
            'is_self': u.id == request.user.id,
        })

    return render(request, 'dashboard/accounts/list.html', {
        'accounts': accounts_data,
        'total_count': len(accounts_data),
        'limited_count': limited_count,
        'partial_count': partial_count,
        'full_count': full_count,
        'type_1_count': limited_count,
        'type_2_count': partial_count,
        'type_3_count': full_count,
        'tenant': tenant,
        'role_choices': [
            (ROLE_LIMITED, 'Limited Access (View all, approve payments & scan QR)'),
            (ROLE_EDITOR, 'Partial Access (Limited + Edit forms & contents, create new forms)'),
            (ROLE_ADMIN, 'Full Access (Complete control + Manage accounts & system)'),
        ],
    })


@login_required(login_url='login')
@admin_required
def account_create_view(request):
    """
    Creates a new dashboard account and binds it to the current tenant with an Access Rule Type.
    """
    if request.method != 'POST':
        return redirect('dashboard-accounts-list')

    tenant = get_current_tenant(request)
    username = request.POST.get('username', '').strip()
    email = request.POST.get('email', '').strip()
    password = request.POST.get('password', '').strip()
    full_name = request.POST.get('full_name', '').strip()
    role = request.POST.get('role', ROLE_LIMITED).strip()

    if not username:
        messages.error(request, "Username is required.")
        return redirect('dashboard-accounts-list')

    if len(username) < 3:
        messages.error(request, "Username must be at least 3 characters.")
        return redirect('dashboard-accounts-list')

    if User.objects.filter(username__iexact=username).exists():
        messages.error(request, f"An account with username '{username}' already exists.")
        return redirect('dashboard-accounts-list')

    if not password or len(password) < 6:
        messages.error(request, "Password must be at least 6 characters.")
        return redirect('dashboard-accounts-list')

    if role not in (ROLE_LIMITED, ROLE_EDITOR, ROLE_ADMIN):
        role = ROLE_LIMITED

    # Split full name into first and last name
    name_parts = full_name.split(' ', 1)
    first_name = name_parts[0] if name_parts else ''
    last_name = name_parts[1] if len(name_parts) > 1 else ''

    try:
        with transaction.atomic():
            new_user = User.objects.create_user(
                username=username,
                email=email,
                password=password,
                first_name=first_name,
                last_name=last_name,
                is_staff=True,
                is_active=True,
            )
            UserTenantRole.objects.update_or_create(
                user=new_user,
                tenant=tenant,
                defaults={'role': role}
            )

        role_label = ROLE_INFO.get(role, {}).get('name', role)
        messages.success(request, f"Account '{username}' created successfully with {role_label}.")
        log_audit_event(
            request,
            action='USER_CREATED',
            entity_type='User',
            entity_id=str(new_user.id),
            metadata={'username': username, 'role': role, 'created_by': request.user.username}
        )
    except Exception as e:
        messages.error(request, f"Error creating account: {str(e)}")

    return redirect('dashboard-accounts-list')


@login_required(login_url='login')
@admin_required
def account_edit_view(request, user_id):
    """
    Updates an existing account's role, status, email, or password.
    """
    if request.method != 'POST':
        return redirect('dashboard-accounts-list')

    tenant = get_current_tenant(request)
    target_user = get_object_or_404(User, id=user_id)

    email = request.POST.get('email', '').strip()
    full_name = request.POST.get('full_name', '').strip()
    role = request.POST.get('role', '').strip()
    is_active = request.POST.get('is_active') == 'on'
    new_password = request.POST.get('new_password', '').strip()

    # Self-protection guards
    if target_user.id == request.user.id:
        if not is_active:
            messages.warning(request, "You cannot deactivate your own logged-in account.")
            is_active = True
        if role != ROLE_ADMIN:
            messages.warning(request, "You cannot demote your own account from Admin.")
            role = ROLE_ADMIN

    # Update basic profile
    if full_name:
        name_parts = full_name.split(' ', 1)
        target_user.first_name = name_parts[0]
        target_user.last_name = name_parts[1] if len(name_parts) > 1 else ''
    target_user.email = email
    target_user.is_active = is_active

    # Optional password change
    if new_password:
        if len(new_password) < 6:
            messages.error(request, "New password must be at least 6 characters.")
            return redirect('dashboard-accounts-list')
        target_user.set_password(new_password)
        messages.info(request, f"Password updated for @{target_user.username}.")

    target_user.save()

    # Update role
    if role in (ROLE_LIMITED, ROLE_EDITOR, ROLE_ADMIN):
        UserTenantRole.objects.update_or_create(
            user=target_user,
            tenant=tenant,
            defaults={'role': role}
        )

    role_label = ROLE_INFO.get(role, {}).get('name', role)
    messages.success(request, f"Account @{target_user.username} updated ({role_label}).")
    return redirect('dashboard-accounts-list')


@login_required(login_url='login')
@admin_required
def account_delete_view(request, user_id):
    """
    Permanently deletes a dashboard user account.
    """
    if request.method != 'POST':
        return redirect('dashboard-accounts-list')

    target_user = get_object_or_404(User, id=user_id)

    # Safeguard 1: Cannot delete self
    if target_user.id == request.user.id:
        messages.error(request, "You cannot delete your own account while logged in.")
        return redirect('dashboard-accounts-list')

    # Safeguard 2: Superuser protection
    if target_user.is_superuser and not request.user.is_superuser:
        messages.error(request, "Only a Superuser can delete another Superuser account.")
        return redirect('dashboard-accounts-list')

    # Safeguard 3: Prevent deleting the last Admin
    admin_count = User.objects.filter(is_superuser=True).count() + UserTenantRole.objects.filter(role__in=('ADMIN', 'OWNER')).count()
    if admin_count <= 1 and target_user.is_superuser:
        messages.error(request, "Cannot delete the only remaining administrator account.")
        return redirect('dashboard-accounts-list')

    username = target_user.username
    target_user.delete()
    messages.success(request, f"Account @{username} has been permanently deleted.")
    log_audit_event(
        request,
        action='USER_DELETED',
        entity_type='User',
        entity_id=str(user_id),
        metadata={'deleted_username': username, 'deleted_by': request.user.username}
    )
    return redirect('dashboard-accounts-list')
