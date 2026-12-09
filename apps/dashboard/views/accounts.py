import re
import secrets
from datetime import timedelta
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.shortcuts import render, redirect, get_object_or_404
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

from apps.tenants.models import Tenant, UserTenantRole, StaffInvitation
from apps.dashboard.views.overview import get_current_tenant
from apps.dashboard.permissions import (
    admin_required, get_user_role,
    ROLE_LIMITED, ROLE_EDITOR, ROLE_ADMIN, ROLE_INFO
)
from apps.audit.services import log_audit_event
from apps.notifications.models import EmailLog
from apps.notifications.services import dispatch_email_message


def _build_invite_url(request, invitation):
    path = reverse('dashboard-account-invite-accept', args=[invitation.token])
    return request.build_absolute_uri(path)


def _send_staff_invite_email(request, invitation):
    """Renders and dispatches the staff invitation email, logging it to EmailLog."""
    invite_url = _build_invite_url(request, invitation)
    role_info = ROLE_INFO.get(invitation.role, ROLE_INFO[ROLE_LIMITED])
    inviter = invitation.invited_by
    invited_by_name = (inviter.get_full_name() or inviter.username) if inviter else 'Administrator'

    html_content = render_to_string('emails/staff_invitation.html', {
        'email': invitation.email,
        'role_name': role_info['name'],
        'role_description': role_info['description'],
        'invited_by_name': invited_by_name,
        'invite_url': invite_url,
    })
    text_content = (
        f"You have been invited by {invited_by_name} to join Nizhal Community Admin Console "
        f"with {role_info['name']}.\n\n"
        f"Complete your account setup here:\n{invite_url}\n\n"
        f"{strip_tags(role_info['description'])}"
    )

    subject = "Invitation: Complete Your Nizhal Community Account Setup"
    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_content,
        from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'noreply@nizhalcommunity.in'),
        to=[invitation.email],
    )
    msg.attach_alternative(html_content, "text/html")

    status, err_msg = dispatch_email_message(msg)

    try:
        EmailLog.objects.create(
            tenant=invitation.tenant,
            recipient_email=invitation.email,
            recipient_name=invitation.email.split('@')[0],
            subject=subject,
            body_html=html_content,
            event_type='STAFF_INVITATION',
            status=status,
            error_message=err_msg,
        )
    except Exception:
        pass

    return status, err_msg, invite_url


@login_required(login_url='login')
@admin_required
def accounts_list_view(request):
    """
    Displays all team/staff accounts with their assigned Access Rules,
    plus pending email invitations.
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

    pending_qs = StaffInvitation.objects.filter(tenant=tenant, is_accepted=False).order_by('-created_at')
    pending_invitations = []
    for inv in pending_qs:
        pending_invitations.append({
            'invite': inv,
            'role_info': ROLE_INFO.get(inv.role, ROLE_INFO[ROLE_LIMITED]),
            'invite_url': _build_invite_url(request, inv),
        })

    return render(request, 'dashboard/accounts/list.html', {
        'accounts': accounts_data,
        'pending_invitations': pending_invitations,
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
def account_invite_send_view(request):
    """
    Creates (or refreshes) a StaffInvitation for an email + access rule and mails the setup link.
    """
    if request.method != 'POST':
        return redirect('dashboard-accounts-list')

    tenant = get_current_tenant(request)
    email = request.POST.get('email', '').strip().lower()
    role = request.POST.get('role', ROLE_LIMITED).strip()

    if not email or '@' not in email or '.' not in email.split('@')[-1]:
        messages.error(request, "Please enter a valid email address.")
        return redirect('dashboard-accounts-list')

    if User.objects.filter(email__iexact=email).exists():
        messages.error(request, f"An account with email '{email}' already exists.")
        return redirect('dashboard-accounts-list')

    if role not in (ROLE_LIMITED, ROLE_EDITOR, ROLE_ADMIN):
        role = ROLE_LIMITED

    invitation = StaffInvitation.objects.filter(
        tenant=tenant,
        email__iexact=email,
        is_accepted=False,
    ).first()

    if invitation:
        invitation.role = role
        invitation.invited_by = request.user
        invitation.token = secrets.token_urlsafe(32)
        invitation.expires_at = timezone.now() + timedelta(days=7)
        invitation.save()
    else:
        invitation = StaffInvitation.objects.create(
            tenant=tenant,
            email=email,
            role=role,
            invited_by=request.user,
        )

    status, err_msg, _ = _send_staff_invite_email(request, invitation)
    role_label = ROLE_INFO.get(role, {}).get('name', role)

    if status == 'SENT':
        messages.success(request, f"Invitation email sent to {email} ({role_label}). They can now fill in their details and save their account.")
    elif status == 'SIMULATED':
        messages.warning(request, f"Invitation created for {email} ({role_label}). Email is in console/simulated mode — you can copy the invite link from Pending Invitations below.")
    else:
        messages.warning(request, f"Invitation created for {email}, but email failed ({err_msg[:120]}). You can copy the invite link below.")

    log_audit_event(
        action='USER_INVITED',
        reference_id=email,
        details={'email': email, 'role': role, 'status': status},
        tenant=tenant,
        actor=request.user.username,
    )
    return redirect('dashboard-accounts-list')


@login_required(login_url='login')
@admin_required
def account_invite_resend_view(request, invite_id):
    if request.method != 'POST':
        return redirect('dashboard-accounts-list')

    tenant = get_current_tenant(request)
    invitation = get_object_or_404(StaffInvitation, id=invite_id, tenant=tenant, is_accepted=False)
    invitation.token = secrets.token_urlsafe(32)
    invitation.expires_at = timezone.now() + timedelta(days=7)
    invitation.invited_by = request.user
    invitation.save()

    status, err_msg, _ = _send_staff_invite_email(request, invitation)
    if status == 'SENT':
        messages.success(request, f"Invitation email resent to {invitation.email}.")
    elif status == 'SIMULATED':
        messages.info(request, f"Invitation link refreshed for {invitation.email} (simulated email mode).")
    else:
        messages.warning(request, f"Invite refreshed, but email send failed: {err_msg[:120]}")

    return redirect('dashboard-accounts-list')


@login_required(login_url='login')
@admin_required
def account_invite_delete_view(request, invite_id):
    if request.method != 'POST':
        return redirect('dashboard-accounts-list')

    tenant = get_current_tenant(request)
    invitation = get_object_or_404(StaffInvitation, id=invite_id, tenant=tenant)
    email = invitation.email
    invitation.delete()
    messages.success(request, f"Cancelled pending invitation for {email}.")
    return redirect('dashboard-accounts-list')


def account_invite_accept_view(request, token):
    """
    Public self-onboarding view where an invited staff member fills in their
    Full Name, Username, and Password to save and activate their account.
    """
    invitation = StaffInvitation.objects.filter(token=token).select_related('tenant').first()

    if not invitation:
        return render(request, 'dashboard/accounts/accept_invite.html', {
            'invalid_title': 'Invalid Invitation Link',
            'invalid_reason': 'This invitation link is invalid or has been cancelled by an administrator.',
        })

    if invitation.is_accepted:
        return render(request, 'dashboard/accounts/accept_invite.html', {
            'invalid_title': 'Account Already Activated',
            'invalid_reason': f'The invitation for {invitation.email} has already been completed. Please sign in with your username and password.',
        })

    if invitation.is_expired:
        return render(request, 'dashboard/accounts/accept_invite.html', {
            'invalid_title': 'Invitation Link Expired',
            'invalid_reason': 'This invitation link has expired. Please ask an administrator to resend your invite.',
        })

    role_info = ROLE_INFO.get(invitation.role, ROLE_INFO[ROLE_LIMITED])
    error_message = None

    if request.method == 'POST':
        full_name = request.POST.get('full_name', '').strip()
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')

        if not full_name:
            error_message = "Please enter your full name."
        elif not username or len(username) < 3:
            error_message = "Username must be at least 3 characters."
        elif not re.match(r'^[A-Za-z0-9_.-]+$', username):
            error_message = "Username may only contain letters, numbers, underscores (_), dots (.), and hyphens (-)."
        elif User.objects.filter(username__iexact=username).exists():
            error_message = f"Username '@{username}' is already taken. Please choose another."
        elif User.objects.filter(email__iexact=invitation.email).exists():
            error_message = f"An account with email '{invitation.email}' already exists. Please sign in."
        elif not password or len(password) < 6:
            error_message = "Password must be at least 6 characters."
        elif password != confirm_password:
            error_message = "Passwords do not match."
        else:
            name_parts = full_name.split(' ', 1)
            first_name = name_parts[0]
            last_name = name_parts[1] if len(name_parts) > 1 else ''

            with transaction.atomic():
                new_user = User.objects.create_user(
                    username=username,
                    email=invitation.email,
                    password=password,
                    first_name=first_name,
                    last_name=last_name,
                    is_staff=True,
                    is_active=True,
                )
                UserTenantRole.objects.update_or_create(
                    user=new_user,
                    tenant=invitation.tenant,
                    defaults={'role': invitation.role},
                )
                invitation.is_accepted = True
                invitation.accepted_user = new_user
                invitation.save()

            log_audit_event(
                action='USER_INVITE_ACCEPTED',
                reference_id=username,
                details={'email': invitation.email, 'role': invitation.role},
                tenant=invitation.tenant,
                actor=username,
            )

            auth_backends = getattr(settings, 'AUTHENTICATION_BACKENDS', [])
            login_backend = auth_backends[0] if auth_backends else 'django.contrib.auth.backends.ModelBackend'
            login(request, new_user, backend=login_backend)
            request.session['active_tenant_id'] = invitation.tenant_id
            messages.success(request, f"Welcome {full_name}! Your account (@{username}) is now active.")
            return redirect('dashboard-overview')

        return render(request, 'dashboard/accounts/accept_invite.html', {
            'invitation': invitation,
            'role_info': role_info,
            'error_message': error_message,
            'form_data': request.POST,
        })

    return render(request, 'dashboard/accounts/accept_invite.html', {
        'invitation': invitation,
        'role_info': role_info,
    })


@login_required(login_url='login')
@admin_required
def account_create_view(request):
    """
    Creates a new dashboard account directly (manual creation option).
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
            action='USER_CREATED',
            reference_id=username,
            details={'username': username, 'role': role, 'created_by': request.user.username},
            tenant=tenant,
            actor=request.user.username,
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

    if target_user.id == request.user.id:
        if not is_active:
            messages.warning(request, "You cannot deactivate your own logged-in account.")
            is_active = True
        if role != ROLE_ADMIN:
            messages.warning(request, "You cannot demote your own account from Admin.")
            role = ROLE_ADMIN

    if full_name:
        name_parts = full_name.split(' ', 1)
        target_user.first_name = name_parts[0]
        target_user.last_name = name_parts[1] if len(name_parts) > 1 else ''
    target_user.email = email
    target_user.is_active = is_active

    if new_password:
        if len(new_password) < 6:
            messages.error(request, "New password must be at least 6 characters.")
            return redirect('dashboard-accounts-list')
        target_user.set_password(new_password)
        messages.info(request, f"Password updated for @{target_user.username}.")

    target_user.save()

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

    if target_user.id == request.user.id:
        messages.error(request, "You cannot delete your own account while logged in.")
        return redirect('dashboard-accounts-list')

    if target_user.is_superuser and not request.user.is_superuser:
        messages.error(request, "Only a Superuser can delete another Superuser account.")
        return redirect('dashboard-accounts-list')

    admin_count = User.objects.filter(is_superuser=True).count() + UserTenantRole.objects.filter(role__in=('ADMIN', 'OWNER')).count()
    if admin_count <= 1 and target_user.is_superuser:
        messages.error(request, "Cannot delete the only remaining administrator account.")
        return redirect('dashboard-accounts-list')

    username = target_user.username
    tenant = get_current_tenant(request)
    target_user.delete()
    messages.success(request, f"Account @{username} has been permanently deleted.")
    log_audit_event(
        action='USER_DELETED',
        reference_id=username,
        details={'deleted_username': username, 'deleted_by': request.user.username},
        tenant=tenant,
        actor=request.user.username,
    )
    return redirect('dashboard-accounts-list')
