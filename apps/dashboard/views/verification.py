import base64
from django.core import signing
from django.http import HttpResponse, Http404
from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q

from apps.verification.models import Verification, PaymentEvidence
from apps.verification.engine import VerificationEngine
from apps.verification.tokens import (
    build_verification_proof_token,
    parse_verification_action_token,
    parse_verification_proof_token,
)
from apps.audit.services import log_audit_event
from apps.dashboard.views.overview import get_current_tenant
from apps.dashboard.views.approvals import request_admin_approval_if_needed


@login_required(login_url='login')
def manual_verification_queue_view(request):
    tenant = get_current_tenant(request)
    verifications_qs = Verification.objects.filter(order__registration__event__tenant=tenant)
    
    queue = list(verifications_qs.filter(
        decision='MANUAL_REVIEW'
    ).select_related('order', 'order__registration', 'order__registration__customer', 'order__registration__event', 'evidence').defer('evidence__image_base64').order_by('-created_at'))

    counts = verifications_qs.aggregate(
        manual_approved=Count('id', filter=Q(decision='MANUAL_APPROVED')),
        rejected=Count('id', filter=Q(decision='REJECTED'))
    )
    manual_approved_count = counts['manual_approved'] or 0
    rejected_count = counts['rejected'] or 0
    total_processed = manual_approved_count + rejected_count
    approval_rate = round((manual_approved_count / max(total_processed, 1)) * 100, 1) if total_processed > 0 else 100.0

    recent_history = list(verifications_qs.exclude(
        decision='MANUAL_REVIEW'
    ).select_related('order', 'order__registration', 'order__registration__customer', 'order__registration__event', 'reviewed_by', 'evidence').defer('evidence__image_base64').order_by('-reviewed_at', '-created_at')[:25])

    return render(request, 'dashboard/verification/queue.html', {
        'queue': queue,
        'recent_history': recent_history,
        'manual_approved_count': manual_approved_count,
        'rejected_count': rejected_count,
        'total_processed': total_processed,
        'approval_rate': approval_rate,
        'tenant': tenant
    })


@login_required(login_url='login')
def delete_payment_image_view(request, verification_id):
    if request.method != 'POST':
        return redirect('dashboard-verification-queue')

    tenant = get_current_tenant(request)
    verification = get_object_or_404(Verification, id=verification_id, order__registration__event__tenant=tenant)
    order = verification.order
    if request_admin_approval_if_needed(
        request,
        tenant,
        'DELETE_PAYMENT_IMAGE',
        f"Delete Payment Proof Image ({order.order_code if order else verification.id})",
        details=f"Verification #{verification.id}",
        payload={'verification_id': verification.id},
    ):
        return redirect(request.META.get('HTTP_REFERER', 'dashboard-verification-queue'))
    deleted = False

    if verification.evidence:
        evidence = verification.evidence
        if evidence.screenshot:
            try:
                evidence.screenshot.delete(save=False)
            except Exception:
                pass
            evidence.screenshot = None
        evidence.image_base64 = ''
        evidence.save()
        deleted = True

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
            deleted = True
        if hasattr(order, 'proof_image') and order.proof_image:
            try:
                order.proof_image.delete(save=False)
            except Exception:
                pass
            order.proof_image = None
            order.save()
            deleted = True

    if deleted:
        log_audit_event(
            action='PAYMENT_IMAGE_DELETED',
            reference_id=order.order_code if order else str(verification.id),
            details={'verification_id': verification.id, 'order_code': order.order_code if order else ''},
            tenant=tenant,
            actor=request.user.username if request.user else 'Admin'
        )
        messages.success(request, f"Payment proof image for order {order.order_code if order else verification.id} has been deleted.")
    else:
        messages.info(request, "No proof image found to delete.")

    return redirect(request.META.get('HTTP_REFERER', 'dashboard-verification-queue'))


@login_required(login_url='login')
def verification_action_view(request, verification_id):
    if request.method != 'POST':
        return redirect('dashboard-verification-queue')

    tenant = get_current_tenant(request)
    verification = get_object_or_404(Verification, id=verification_id, order__registration__event__tenant=tenant)
    action = request.POST.get('action')
    notes = request.POST.get('notes', '').strip()

    user = request.user if request.user.is_authenticated else None

    if action == 'APPROVE':
        VerificationEngine.manual_approve(verification.order, reviewer_user=user, notes=notes or 'Approved by admin review')
        messages.success(request, f"Order {verification.order.order_code} has been approved and marked as Payment Received!")
    elif action == 'REJECT':
        VerificationEngine.manual_reject(verification.order, reviewer_user=user, notes=notes or 'Rejected by Admin')
        messages.warning(request, f"Order {verification.order.order_code} has been marked as Not Received.")
    elif action == 'DELETE':
        order_code = verification.order.order_code
        if request_admin_approval_if_needed(
            request,
            tenant,
            'DELETE_VERIFICATION',
            f"Delete Verification Log ({order_code})",
            details=f"Verification #{verification.id} • Decision: {verification.decision}",
            payload={'verification_id': verification.id},
        ):
            return redirect('dashboard-verification-queue')
        log_audit_event(
            action='VERIFICATION_LOG_DELETED',
            reference_id=order_code,
            details={'verification_id': verification.id, 'decision': verification.decision},
            tenant=tenant,
            actor=user.username if user else 'Admin'
        )
        verification.delete()
        messages.success(request, f"Verification log for order {order_code} has been deleted.")
    elif action == 'DELETE_IMAGE':
        order = verification.order
        if request_admin_approval_if_needed(
            request,
            tenant,
            'DELETE_PAYMENT_IMAGE',
            f"Delete Payment Proof Image ({order.order_code if order else verification.id})",
            details=f"Verification #{verification.id}",
            payload={'verification_id': verification.id},
        ):
            return redirect('dashboard-verification-queue')
        deleted = False
        if verification.evidence:
            if verification.evidence.screenshot:
                try:
                    verification.evidence.screenshot.delete(save=False)
                except Exception:
                    pass
                verification.evidence.screenshot = None
            verification.evidence.image_base64 = ''
            verification.evidence.save()
            deleted = True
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
                deleted = True
            if hasattr(order, 'proof_image') and order.proof_image:
                try:
                    order.proof_image.delete(save=False)
                except Exception:
                    pass
                order.proof_image = None
                order.save()
                deleted = True
        log_audit_event('PAYMENT_IMAGE_DELETED', verification.order.order_code, {'verification_id': verification.id}, tenant=tenant, actor=user.username if user else 'Admin')
        messages.success(request, f"Payment proof image for order {verification.order.order_code} has been deleted.")

    return redirect('dashboard-verification-queue')


@login_required(login_url='login')
def verification_bulk_action_view(request):
    if request.method != 'POST':
        return redirect('dashboard-verification-queue')

    tenant = get_current_tenant(request)
    action = request.POST.get('action')
    ids_raw = request.POST.getlist('selected_ids')
    if not ids_raw:
        val = request.POST.get('selected_ids', '')
        ids_raw = [val] if val else []
    
    verification_ids = []
    for raw_id in ids_raw:
        if isinstance(raw_id, str):
            for part in raw_id.split(','):
                part = part.strip()
                if part.isdigit():
                    verification_ids.append(int(part))

    if not verification_ids:
        messages.warning(request, "No verification logs selected.")
        return redirect('dashboard-verification-queue')

    verifications = list(Verification.objects.filter(
        id__in=verification_ids,
        order__registration__event__tenant=tenant
    ).select_related('order', 'order__registration', 'order__registration__event', 'evidence'))

    user = request.user if request.user.is_authenticated else None
    count = len(verifications)

    if count == 0:
        messages.warning(request, "Selected logs were not found.")
        return redirect('dashboard-verification-queue')

    if action == 'APPROVE':
        for v in verifications:
            VerificationEngine.manual_approve(v.order, reviewer_user=user, notes=notes or 'Bulk approved by admin')
        messages.success(request, f"Successfully marked {count} order(s) as Payment Received.")
    elif action == 'REJECT':
        for v in verifications:
            VerificationEngine.manual_reject(v.order, reviewer_user=user, notes=notes or 'Rejected by Admin')
        messages.warning(request, f"Successfully marked {count} order(s) as Not Received.")
    elif action == 'DELETE':
        if request_admin_approval_if_needed(
            request,
            tenant,
            'DELETE_VERIFICATIONS_BULK',
            f"Delete {count} Verification Log(s)",
            details=", ".join([v.order.order_code for v in verifications[:8]]) + ("..." if count > 8 else ""),
            payload={'verification_ids': [v.id for v in verifications]},
        ):
            return redirect('dashboard-verification-queue')
        for v in verifications:
            log_audit_event(
                action='VERIFICATION_LOG_DELETED',
                reference_id=v.order.order_code,
                details={'verification_id': v.id, 'decision': v.decision},
                tenant=tenant,
                actor=user.username if user else 'Admin'
            )
            v.delete()
        messages.success(request, f"Successfully deleted {count} verification log(s).")
    elif action == 'DELETE_IMAGE':
        if request_admin_approval_if_needed(
            request,
            tenant,
            'DELETE_PAYMENT_IMAGES_BULK',
            f"Bulk Delete Payment Proof Images ({count} verification(s))",
            details=", ".join([v.order.order_code for v in verifications[:8]]) + ("..." if count > 8 else ""),
            payload={'verification_ids': [v.id for v in verifications]},
        ):
            return redirect('dashboard-verification-queue')
        deleted_count = 0
        for v in verifications:
            if v.evidence and (v.evidence.image_base64 or v.evidence.screenshot):
                if v.evidence.screenshot:
                    try:
                        v.evidence.screenshot.delete(save=False)
                    except Exception:
                        pass
                    v.evidence.screenshot = None
                v.evidence.image_base64 = ''
                v.evidence.save()
                deleted_count += 1
                log_audit_event('PAYMENT_IMAGE_DELETED', v.order.order_code, {'verification_id': v.id}, tenant=tenant, actor=user.username if user else 'Admin')
        messages.success(request, f"Successfully purged payment proof images for {deleted_count} record(s).")
    else:
        messages.error(request, "Invalid action requested.")

    return redirect('dashboard-verification-queue')


def _serve_evidence_image_response(evidence, order_code):
    """Decodes stored Base64 or ImageField payment proof into an inline HTTP image response."""
    if not evidence:
        raise Http404("Payment proof not found")

    if evidence.image_base64:
        try:
            raw_val = evidence.image_base64
            if ',' in raw_val:
                header, data = raw_val.split(',', 1)
                mime = header.split(';')[0].replace('data:', '') or 'image/png'
            else:
                mime = 'image/png'
                data = raw_val
            raw_bytes = base64.b64decode(data)
            response = HttpResponse(raw_bytes, content_type=mime)
            response['Content-Disposition'] = f'inline; filename="receipt_{order_code}.png"'
            response['Cache-Control'] = 'private, max-age=86400'
            return response
        except Exception:
            pass

    if evidence.screenshot:
        try:
            content_file = evidence.screenshot.open('rb')
            response = HttpResponse(content_file.read(), content_type='image/png')
            response['Cache-Control'] = 'private, max-age=86400'
            return response
        except Exception:
            pass

    raise Http404("No image data available for this payment")


@login_required(login_url='login')
def view_payment_proof_image(request, order_code):
    tenant = get_current_tenant(request)
    evidence = None
    verification = Verification.objects.filter(
        order__order_code=order_code,
        order__registration__event__tenant=tenant
    ).select_related('evidence', 'order').first()

    if verification and verification.evidence:
        evidence = verification.evidence
    else:
        from apps.payments.models import Order
        order = Order.objects.filter(order_code=order_code, registration__event__tenant=tenant).first()
        if order:
            evidence = order.evidence_records.first()

    return _serve_evidence_image_response(evidence, order_code)


def verification_email_proof_view(request, token):
    """Serves payment proof image using the signed token embedded in admin review emails."""
    try:
        payload = parse_verification_proof_token(token)
    except (signing.BadSignature, signing.SignatureExpired):
        raise Http404("Invalid or expired proof link")

    evidence = PaymentEvidence.objects.filter(
        id=payload.get('eid'),
        order__order_code=payload.get('oid'),
    ).select_related('order').first()
    return _serve_evidence_image_response(evidence, payload.get('oid', 'proof'))


def verification_email_action_view(request, token):
    """
    Confirmation and execution endpoint for Approve / Decline links sent to Nizhal mail.
    GET shows a confirmation card (preventing email scanners from mutating state);
    POST executes VerificationEngine.manual_approve or manual_reject.
    """
    try:
        payload = parse_verification_action_token(token)
    except signing.SignatureExpired:
        return render(request, 'dashboard/verification/email_action.html', {
            'invalid_title': 'Review Link Expired',
            'invalid_reason': 'This transaction review link has expired. Please review the transaction in the Verification Queue.',
        })
    except signing.BadSignature:
        return render(request, 'dashboard/verification/email_action.html', {
            'invalid_title': 'Invalid Review Link',
            'invalid_reason': 'This transaction review link is invalid or tampered. Please review it from the Verification Queue.',
        })

    vid = payload.get('vid')
    oid = payload.get('oid')
    token_action = payload.get('action')
    if token_action not in ('APPROVE', 'REJECT', 'REVIEW'):
        token_action = 'REVIEW'

    verification = Verification.objects.select_related(
        'order',
        'order__registration',
        'order__registration__customer',
        'order__registration__event',
        'reviewed_by',
        'evidence',
    ).defer('evidence__image_base64').filter(id=vid, order__order_code=oid).first()

    if not verification or not verification.order:
        return render(request, 'dashboard/verification/email_action.html', {
            'invalid_title': 'Transaction Not Found',
            'invalid_reason': 'This transaction record no longer exists or has already been removed.',
        })

    order = verification.order
    registration = order.registration
    customer = registration.customer
    event = registration.event

    proof_preview_url = ''
    if verification.evidence and verification.evidence.has_image:
        proof_token = build_verification_proof_token(verification.evidence.id, order.order_code)
        proof_preview_url = reverse('dashboard-verification-email-proof', kwargs={'token': proof_token})

    context = {
        'verification': verification,
        'order': order,
        'registration': registration,
        'customer': customer,
        'event': event,
        'selected_action': token_action,
        'proof_preview_url': proof_preview_url,
    }

    if verification.decision != 'MANUAL_REVIEW':
        context['already_processed'] = True
        return render(request, 'dashboard/verification/email_action.html', context)

    if request.method == 'POST':
        chosen_action = request.POST.get('action')
        if chosen_action not in ('APPROVE', 'REJECT'):
            chosen_action = token_action if token_action in ('APPROVE', 'REJECT') else 'APPROVE'
        notes = request.POST.get('notes', '').strip()
        reviewer = request.user if request.user.is_authenticated else None

        if chosen_action == 'APPROVE':
            VerificationEngine.manual_approve(
                order,
                reviewer_user=reviewer,
                notes=notes or 'Approved via email review',
            )
        else:
            VerificationEngine.manual_reject(
                order,
                reviewer_user=reviewer,
                notes=notes or 'Declined via email review',
            )

        verification.refresh_from_db()
        context['verification'] = verification
        context['completed_action'] = chosen_action
        return render(request, 'dashboard/verification/email_action.html', context)

    return render(request, 'dashboard/verification/email_action.html', context)
