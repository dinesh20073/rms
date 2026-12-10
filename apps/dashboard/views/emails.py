from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponse
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q

from apps.registrations.models import Registration
from apps.notifications.models import EmailLog
from apps.dashboard.views.overview import get_current_tenant
from apps.dashboard.views.approvals import request_admin_approval_if_needed


@login_required(login_url='login')
def email_logs_view(request):
    tenant = get_current_tenant(request)
    logs_qs = EmailLog.objects.filter(tenant=tenant).order_by('-sent_at')

    search_query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', '').strip()
    event_type_filter = request.GET.get('event_type', '').strip()

    counts = logs_qs.aggregate(
        total_count=Count('id'),
        sent_count=Count('id', filter=Q(status='SENT')),
        simulated_count=Count('id', filter=Q(status='SIMULATED')),
        failed_count=Count('id', filter=Q(status='FAILED')),
    )
    total_count = counts['total_count'] or 0
    sent_count = counts['sent_count'] or 0
    simulated_count = counts['simulated_count'] or 0
    failed_count = counts['failed_count'] or 0

    if status_filter:
        logs_qs = logs_qs.filter(status=status_filter)
    if event_type_filter:
        logs_qs = logs_qs.filter(event_type=event_type_filter)
    if search_query:
        logs_qs = logs_qs.filter(
            Q(subject__icontains=search_query) |
            Q(recipient_name__icontains=search_query) |
            Q(recipient_email__icontains=search_query) |
            Q(body_html__icontains=search_query)
        )

    logs = list(logs_qs[:100])
    selected_id = request.GET.get('id', '')
    selected_email = None
    if selected_id:
        selected_email = next((e for e in logs if str(e.id) == selected_id), None)
    if not selected_email and logs:
        selected_email = logs[0]

    return render(request, 'dashboard/notifications/emails.html', {
        'email_logs': logs,
        'selected_email': selected_email,
        'total_count': total_count,
        'sent_count': sent_count,
        'simulated_count': simulated_count,
        'failed_count': failed_count,
        'search_query': search_query,
        'status_filter': status_filter,
        'event_type_filter': event_type_filter,
        'tenant': tenant
    })


@login_required(login_url='login')
def resend_email_log_view(request, email_id):
    tenant = get_current_tenant(request)
    email_log = get_object_or_404(EmailLog, id=email_id, tenant=tenant)
    from django.core.mail import send_mail
    from django.conf import settings
    
    # If this is a registration pass, re-render fresh HTML with latest centered template
    if email_log.event_type == 'REGISTRATION_COMPLETED':
        reg = Registration.objects.filter(customer__email=email_log.recipient_email, status='COMPLETED', event__tenant=tenant).order_by('-created_at').first()
        if reg:
            try:
                from apps.notifications.services import BANNER_WEB_URL, get_attendee_qr_web_url
                from django.template.loader import render_to_string
                customer = reg.customer
                event = reg.event
                order = getattr(reg, 'order', None)
                pass_code = getattr(reg, 'attendee_pass', None).pass_code if hasattr(reg, 'attendee_pass') and reg.attendee_pass else reg.registration_code
                attendee = getattr(reg, 'attendee_pass', None)
                ticket_count = getattr(reg, 'ticket_count', 1) or 1
                unit_fee = event.registration_fee or 0
                attendee_list = [{'index': 1, 'name': customer.name.title() + ' (Primary)', 'age': '-', 'gender': '-', 'type': 'Primary Ticket Holder', 'email': customer.email, 'phone': customer.phone or '-', 'amount': unit_fee}]
                email_context = {'registration': reg, 'customer': customer, 'event': event, 'order': order, 'attendee': attendee, 'pass_code': pass_code, 'banner_src': BANNER_WEB_URL, 'qr_src': get_attendee_qr_web_url(pass_code), 'attendee_list': attendee_list, 'ticket_count': ticket_count, 'unit_fee': unit_fee}
                fresh_html = render_to_string('emails/registration_confirmed.html', email_context)
                email_log.body_html = fresh_html
                email_log.save(update_fields=['body_html'])
            except Exception:
                pass
    elif email_log.event_type == 'MANUAL_REVIEW_ALERT':
        import re
        match = re.search(r'\((ORD-[A-Za-z0-9-]+)\)', email_log.subject or '')
        if match:
            from apps.payments.models import Order
            from apps.notifications.services import build_admin_transaction_alert_html
            order = Order.objects.select_related('registration', 'registration__customer', 'registration__event').filter(
                order_code=match.group(1),
                registration__event__tenant=tenant,
            ).first()
            if order and order.registration:
                try:
                    fresh_html, _, _, _, _ = build_admin_transaction_alert_html(order.registration, request=request)
                    email_log.body_html = fresh_html
                    email_log.save(update_fields=['body_html'])
                except Exception:
                    pass

    has_creds = bool(getattr(settings, 'EMAIL_HOST_USER', None) and getattr(settings, 'EMAIL_HOST_PASSWORD', None))
    backend = getattr(settings, 'EMAIL_BACKEND', '')
    
    if 'smtp' in backend.lower() and not has_creds:
        email_log.status = 'SIMULATED'
        email_log.error_message = 'Simulated: EMAIL_HOST_USER and EMAIL_HOST_PASSWORD (Gmail App Password) not configured in environment.'
        email_log.save()
        messages.warning(
            request, 
            "Email simulated: Please configure EMAIL_HOST_USER and EMAIL_HOST_PASSWORD (Gmail 16-character App Password) in your Vercel Environment Variables to dispatch live emails."
        )
        return redirect(f"/dashboard/emails/?id={email_id}")

    try:
        send_mail(
            subject=email_log.subject,
            message="Please find your official Nizhal Community pass attached.",
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email_log.recipient_email],
            html_message=email_log.body_html,
            fail_silently=False
        )
        if has_creds:
            email_log.status = 'SENT'
            email_log.error_message = ''
            messages.success(request, f"Real email dispatched successfully to {email_log.recipient_email}!")
        else:
            email_log.status = 'SIMULATED'
            email_log.error_message = 'Simulated delivery (console backend active)'
            messages.info(request, f"Email logged and simulated in console for {email_log.recipient_email}.")
        email_log.save()
    except Exception as e:
        err_str = str(e)
        email_log.status = 'FAILED'
        email_log.error_message = err_str
        email_log.save()
        if '530' in err_str or 'Authentication' in err_str or 'Username and Password not accepted' in err_str:
            messages.error(
                request,
                "Gmail SMTP authentication failed. Please configure your EMAIL_HOST_USER and 16-character Google App Password in Vercel settings."
            )
        else:
            messages.error(request, f"Email delivery failed: {err_str[:160]}")
        
    return redirect(f"/dashboard/emails/?id={email_id}")


@login_required(login_url='login')
def email_preview_view(request, email_id):
    tenant = get_current_tenant(request)
    email_log = get_object_or_404(EmailLog, id=email_id, tenant=tenant)
    html = email_log.body_html or ''
    
    # Ensure clean bounds and responsive preview formatting with pure white canvas
    bounds_css = """
    <style id="nizhal-email-bounds-fix">
        html, body {
            background-color: #ffffff !important;
            margin: 0 !important;
            padding: 0 !important;
            min-height: 100vh !important;
            box-sizing: border-box !important;
        }
        table.ticket-card, table.email-card, .ticket-card, .email-card {
            width: 100% !important;
            max-width: 600px !important;
            margin: 0 auto !important;
            background-color: #ffffff !important;
            box-shadow: none !important;
            border: 1px solid #000000 !important;
            border-radius: 0 !important;
            overflow: hidden !important;
        }
        img {
            max-width: 100% !important;
            height: auto !important;
        }
    </style>
    """
    if '</head>' in html:
        html = html.replace('</head>', bounds_css + '</head>')
    elif '<body>' in html:
        html = html.replace('<body>', '<head>' + bounds_css + '</head><body>')
    else:
        html = '<!DOCTYPE html><html><head>' + bounds_css + '</head><body>' + html + '</body></html>'
        
    return HttpResponse(html, content_type='text/html; charset=utf-8')


@login_required(login_url='login')
def clear_email_logs_view(request):
    if request.method == 'POST':
        tenant = get_current_tenant(request)
        status_filter = request.POST.get('status', '').strip()

        qs = EmailLog.objects.filter(tenant=tenant)
        if status_filter in ['SENT', 'SIMULATED', 'FAILED']:
            qs = qs.filter(status=status_filter)
            target_count = qs.count()
            if request_admin_approval_if_needed(
                request,
                tenant,
                'CLEAR_EMAIL_LOGS',
                f"Empty {status_filter.lower()} Email Logs ({target_count})",
                details=f"Filter: {status_filter}",
                payload={'status_filter': status_filter},
            ):
                return redirect('dashboard-email-logs')
            count, _ = qs.delete()
            messages.success(request, f"Successfully emptied {count} {status_filter.lower()} email log(s).")
        else:
            target_count = qs.count()
            if request_admin_approval_if_needed(
                request,
                tenant,
                'CLEAR_EMAIL_LOGS',
                f"Empty All Email Logs ({target_count})",
                details="All email log entries",
                payload={'status_filter': ''},
            ):
                return redirect('dashboard-email-logs')
            count, _ = qs.delete()
            messages.success(request, f"Successfully emptied all {count} email log(s).")
            
    return redirect('dashboard-email-logs')


@login_required(login_url='login')
def delete_email_log_view(request, email_id):
    if request.method == 'POST':
        tenant = get_current_tenant(request)
        email_log = get_object_or_404(EmailLog, id=email_id, tenant=tenant)
        recipient = email_log.recipient_email
        if request_admin_approval_if_needed(
            request,
            tenant,
            'DELETE_EMAIL_LOG',
            f"Delete Email Log ({recipient})",
            details=f"Subject: {email_log.subject} • Status: {email_log.status}",
            payload={'email_id': email_log.id},
        ):
            return redirect('dashboard-email-logs')
        email_log.delete()
        messages.success(request, f"Deleted email log for {recipient}.")
    return redirect('dashboard-email-logs')
