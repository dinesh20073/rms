from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.shortcuts import render, redirect, get_object_or_404

from apps.audit.services import log_audit_event
from apps.dashboard.permissions import (
    admin_required, get_user_role, user_has_role,
    ROLE_ADMIN, ROLE_LIMITED, ROLE_INFO
)
from apps.dashboard.views.overview import get_current_tenant
from apps.events.models import Event
from apps.forms_builder.models import Form, FormField
from apps.notifications.models import EmailLog
from apps.registrations.models import Registration
from apps.tenants.models import ActionApprovalRequest
from apps.verification.models import Verification, PaymentEvidence


def clear_approval_count_cache(tenant_id=None):
    """Invalidate the cached pending approval count in context_processors."""
    try:
        from apps.dashboard import context_processors
        if tenant_id is not None:
            context_processors._APPROVAL_COUNT_CACHE.pop(tenant_id, None)
        else:
            context_processors._APPROVAL_COUNT_CACHE.clear()
    except Exception:
        pass


def request_admin_approval_if_needed(request, tenant, action_type, title, details='', payload=None):
    """
    Checks whether the current user has Full Access (ROLE_ADMIN).
    - If ROLE_ADMIN: returns False (the caller executes the deletion immediately).
    - If Limited or Partial: creates an ActionApprovalRequest for Admin review,
      shows a confirmation info message, and returns True (caller must NOT delete).
    """
    if user_has_role(request.user, ROLE_ADMIN, tenant):
        return False

    user_role = get_user_role(request.user, tenant) or ROLE_LIMITED
    ActionApprovalRequest.objects.create(
        tenant=tenant,
        requested_by=request.user,
        requester_role=user_role,
        action_type=action_type,
        title=(title or action_type)[:255],
        details=details or '',
        payload=payload or {},
    )
    clear_approval_count_cache(tenant.id if tenant else None)

    log_audit_event(
        action='APPROVAL_REQUESTED',
        reference_id=action_type,
        details={'title': title, 'details': details, 'requester_role': user_role},
        tenant=tenant,
        actor=request.user.username if request.user else 'Staff',
    )
    messages.info(
        request,
        f"Approval Request Sent: Limited/Partial accounts cannot delete directly. \"{title}\" is waiting for Admin approval."
    )
    return True


def _purge_registration_images(reg):
    """Removes stored payment proof images for a registration without deleting the record."""
    purged = False
    if hasattr(reg, 'order') and reg.order:
        for ev in PaymentEvidence.objects.filter(order=reg.order):
            if ev.screenshot:
                try:
                    ev.screenshot.delete(save=False)
                except Exception:
                    pass
                ev.screenshot = None
            ev.image_base64 = ''
            ev.save()
            purged = True
        if hasattr(reg.order, 'proof_image') and reg.order.proof_image:
            try:
                reg.order.proof_image.delete(save=False)
            except Exception:
                pass
            reg.order.proof_image = None
            reg.order.save()
            purged = True
        if hasattr(reg.order, 'verification') and reg.order.verification and reg.order.verification.evidence:
            vev = reg.order.verification.evidence
            if vev.screenshot:
                try:
                    vev.screenshot.delete(save=False)
                except Exception:
                    pass
                vev.screenshot = None
            vev.image_base64 = ''
            vev.save()
            purged = True
    return purged


def _purge_verification_images(verification):
    """Removes stored payment proof images for a verification record."""
    purged = False
    if verification.evidence:
        if verification.evidence.screenshot:
            try:
                verification.evidence.screenshot.delete(save=False)
            except Exception:
                pass
            verification.evidence.screenshot = None
        verification.evidence.image_base64 = ''
        verification.evidence.save()
        purged = True

    order = verification.order
    if order:
        for ev in order.evidence_records.all():
            if ev.screenshot:
                try:
                    ev.screenshot.delete(save=False)
                except Exception:
                    pass
                ev.screenshot = None
            ev.image_base64 = ''
            ev.save()
            purged = True
        if hasattr(order, 'proof_image') and order.proof_image:
            try:
                order.proof_image.delete(save=False)
            except Exception:
                pass
            order.proof_image = None
            order.save()
            purged = True
    return purged


def _execute_approved_action(approval_req, admin_user):
    """Executes the underlying delete operation for an approved ActionApprovalRequest."""
    tenant = approval_req.tenant
    action = approval_req.action_type
    payload = approval_req.payload or {}
    actor = admin_user.username if admin_user else 'Admin'

    if action == 'DELETE_EVENT':
        event = Event.objects.filter(id=payload.get('event_id'), tenant=tenant).first()
        if not event:
            return "Event was already deleted or not found."
        title = event.title
        code = event.event_code
        event.delete()
        log_audit_event('EVENT_DELETED', code, {'title': title, 'approved_for': approval_req.requested_by.username}, tenant=tenant, actor=actor)
        return f"Event '{title}' ({code}) deleted."

    elif action == 'DELETE_FORM_FIELD':
        field = FormField.objects.filter(
            id=payload.get('field_id'),
            form__event_id=payload.get('event_id'),
            form__event__tenant=tenant,
        ).first()
        if not field:
            return "Form question was already removed."
        label = field.label
        field.delete()
        return f"Form question '{label}' deleted."

    elif action == 'CLEAR_FORM_FIELDS':
        form_obj = Form.objects.filter(event_id=payload.get('event_id'), event__tenant=tenant).first()
        if not form_obj:
            return "Form not found."
        count, _ = form_obj.fields.all().delete()
        return f"Cleared {count} question(s) from form '{form_obj.event.title}'."

    elif action == 'RESET_FORM_FIELDS':
        form_obj = Form.objects.filter(event_id=payload.get('event_id'), event__tenant=tenant).first()
        if not form_obj:
            return "Form not found."
        form_obj.fields.all().delete()
        form_obj.create_default_fields()
        return f"Reset form '{form_obj.event.title}' to default questions."

    elif action == 'DELETE_REGISTRATIONS':
        reg_codes = payload.get('reg_codes') or []
        qs = Registration.objects.filter(
            Q(registration_code__in=reg_codes) | Q(id__in=[int(c) for c in reg_codes if str(c).isdigit()]),
            event__tenant=tenant,
        ).select_related('event', 'customer')
        regs = list(qs)
        for reg in regs:
            log_audit_event('REGISTRATION_DELETED', reg.registration_code, {'event': reg.event.title, 'customer': reg.customer.name, 'approved_for': approval_req.requested_by.username}, tenant=tenant, actor=actor)
            reg.delete()
        return f"Deleted {len(regs)} registration record(s)."

    elif action == 'DELETE_REG_IMAGES':
        reg_codes = payload.get('reg_codes') or []
        qs = Registration.objects.filter(
            Q(registration_code__in=reg_codes) | Q(id__in=[int(c) for c in reg_codes if str(c).isdigit()]),
            event__tenant=tenant,
        ).select_related('order')
        purged = 0
        for reg in qs:
            if _purge_registration_images(reg):
                purged += 1
        return f"Purged payment proof images for {purged} registration(s)."

    elif action in ('DELETE_VERIFICATION', 'DELETE_VERIFICATIONS_BULK'):
        v_ids = payload.get('verification_ids') or []
        if payload.get('verification_id'):
            v_ids.append(payload.get('verification_id'))
        qs = Verification.objects.filter(id__in=v_ids, order__registration__event__tenant=tenant).select_related('order')
        verifications = list(qs)
        for v in verifications:
            log_audit_event('VERIFICATION_LOG_DELETED', v.order.order_code, {'verification_id': v.id, 'approved_for': approval_req.requested_by.username}, tenant=tenant, actor=actor)
            v.delete()
        return f"Deleted {len(verifications)} verification record(s)."

    elif action in ('DELETE_PAYMENT_IMAGE', 'DELETE_PAYMENT_IMAGES_BULK'):
        v_ids = payload.get('verification_ids') or []
        if payload.get('verification_id'):
            v_ids.append(payload.get('verification_id'))
        qs = Verification.objects.filter(id__in=v_ids, order__registration__event__tenant=tenant).select_related('order', 'evidence')
        purged = 0
        for v in qs:
            if _purge_verification_images(v):
                purged += 1
                log_audit_event('PAYMENT_IMAGE_DELETED', v.order.order_code if v.order else str(v.id), {'verification_id': v.id, 'approved_for': approval_req.requested_by.username}, tenant=tenant, actor=actor)
        return f"Purged payment proof images for {purged} record(s)."

    elif action == 'DELETE_EMAIL_LOG':
        email_log = EmailLog.objects.filter(id=payload.get('email_id'), tenant=tenant).first()
        if not email_log:
            return "Email log was already deleted."
        recipient = email_log.recipient_email
        email_log.delete()
        return f"Deleted email log for {recipient}."

    elif action == 'CLEAR_EMAIL_LOGS':
        status_filter = (payload.get('status_filter') or '').strip()
        qs = EmailLog.objects.filter(tenant=tenant)
        if status_filter in ('SENT', 'SIMULATED', 'FAILED'):
            qs = qs.filter(status=status_filter)
        count, _ = qs.delete()
        return f"Emptied {count} email log(s)."

    return "Action executed."


@login_required(login_url='login')
@admin_required
def approvals_list_view(request):
    """
    Admin-only queue displaying pending delete/destructive requests from Limited
    and Partial accounts. Once approved or rejected, the request log is deleted.
    """
    tenant = get_current_tenant(request)
    pending_qs = ActionApprovalRequest.objects.filter(tenant=tenant).select_related('requested_by').order_by('-created_at')

    requests_data = []
    for req in pending_qs:
        role_info = ROLE_INFO.get(req.requester_role, ROLE_INFO[ROLE_LIMITED])
        requests_data.append({
            'req': req,
            'role_info': role_info,
        })

    return render(request, 'dashboard/approvals/list.html', {
        'approval_requests': requests_data,
        'total_count': len(requests_data),
        'tenant': tenant,
    })


@login_required(login_url='login')
@admin_required
def approval_action_view(request, request_id):
    """
    Approves (executes target deletion) or Rejects a pending request,
    then deletes the approval request log immediately.
    """
    if request.method != 'POST':
        return redirect('dashboard-approvals-list')

    tenant = get_current_tenant(request)
    approval_req = get_object_or_404(ActionApprovalRequest, id=request_id, tenant=tenant)
    decision = request.POST.get('decision', '').strip().upper()
    req_title = approval_req.title

    if decision == 'APPROVE':
        try:
            with transaction.atomic():
                summary = _execute_approved_action(approval_req, request.user)
                approval_req.delete()
            clear_approval_count_cache(tenant.id if tenant else None)
            messages.success(request, f"Approved & Executed: {summary} (Request log removed.)")
        except Exception as e:
            messages.error(request, f"Failed to execute '{req_title}': {str(e)}")
    elif decision == 'REJECT':
        approval_req.delete()
        clear_approval_count_cache(tenant.id if tenant else None)
        messages.warning(request, f"Rejected: '{req_title}' was declined and the request log was removed.")
    else:
        messages.error(request, "Invalid decision.")

    return redirect('dashboard-approvals-list')
