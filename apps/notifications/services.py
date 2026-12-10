import io
import os
import base64
import qrcode
from django.core.mail import EmailMultiAlternatives, send_mail
from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone
from apps.notifications.models import EmailLog
from apps.audit.services import log_audit_event
from apps.verification.tokens import (
    build_verification_email_token,
    build_verification_proof_token,
)

# Direct permanent public HTTPS URL for the Nizhal Event Banner (no attachments)
BANNER_WEB_URL = "https://iili.io/ndZzewv.png"

def get_attendee_qr_web_url(pass_code):
    """Returns direct public HTTPS URL for the QR code image."""
    return f"https://api.qrserver.com/v1/create-qr-code/?size=120x120&data={pass_code}&margin=1"

def generate_attendee_qr_bytes(pass_code):
    """Generates raw PNG bytes for the individual attendee pass QR code."""
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=6,
        border=1,
    )
    qr.add_data(pass_code)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#0f172a", back_color="#ffffff").convert('RGB')
    
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    return buffer.getvalue()

def generate_attendee_qr_base64(pass_code):
    """Generates an embedded PNG Base64 data URI for the individual's attendee pass QR code."""
    raw_bytes = generate_attendee_qr_bytes(pass_code)
    return base64.b64encode(raw_bytes).decode('utf-8')

def get_banner_base64():
    """Returns Base64 string of email-optimized Nizhal banner for local dashboard preview."""
    banner_path = os.path.join(settings.BASE_DIR, 'static', 'images', 'nizhal_banner_email.jpg')
    if not os.path.exists(banner_path):
        banner_path = os.path.join(settings.BASE_DIR, 'static', 'images', 'nizhal_banner_image.png')
    if os.path.exists(banner_path):
        with open(banner_path, 'rb') as f:
            return base64.b64encode(f.read()).decode('utf-8')
    return ''

def dispatch_email_message(msg):
    """
    Safely sends an email message or logs it gracefully as simulated.
    Prevents unauthenticated socket errors (such as Gmail 530 Authentication Required)
    when environment credentials (EMAIL_HOST_USER, EMAIL_HOST_PASSWORD) are unset.
    Returns: (status, error_msg) where status is 'SENT', 'SIMULATED', or 'FAILED'.
    """
    has_creds = bool(getattr(settings, 'EMAIL_HOST_USER', None) and getattr(settings, 'EMAIL_HOST_PASSWORD', None))
    backend = getattr(settings, 'EMAIL_BACKEND', '')

    # If backend is SMTP but credentials are missing in env, do not attempt live network socket
    if 'smtp' in backend.lower() and not has_creds:
        return 'SIMULATED', 'Simulated in database (EMAIL_HOST_USER & EMAIL_HOST_PASSWORD not configured in environment)'

    try:
        msg.send(fail_silently=False)
        return ('SENT' if has_creds else 'SIMULATED'), ('' if has_creds else 'Simulated via console backend')
    except Exception as e:
        err_str = str(e)
        if '530' in err_str or 'Authentication' in err_str or 'Username and Password not accepted' in err_str:
            err_str = 'Gmail SMTP Authentication Failed: Please check EMAIL_HOST_USER and 16-character Gmail App Password.'
        return 'FAILED', err_str

def send_registration_success_email(registration):
    """
    Sends confirmation email with images loading directly from the web (zero email attachments).
    Logs email record in EmailLog for admin review and simulator preview.
    """
    from apps.registrations.models import Attendee
    
    customer = registration.customer
    event = registration.event
    order = getattr(registration, 'order', None)
    attendee = getattr(registration, 'attendee_pass', None)
    if not attendee:
        attendee, _ = Attendee.objects.get_or_create(registration=registration)

    pass_code = attendee.pass_code if attendee else (order.order_code if order else "PASS-CONFIRMED")
    
    banner_url = BANNER_WEB_URL
    qr_url = get_attendee_qr_web_url(pass_code)

    responses = registration.form_responses or {}
    def to_proper_case(val):
        if not val or str(val).strip() in ('-', '', 'None'):
            return '-'
        return str(val).strip().title()

    raw_tc = responses.get('Ticket Count') or responses.get('ticket_count') or 1
    try:
        ticket_count = int(raw_tc)
    except (ValueError, TypeError):
        ticket_count = 1

    if event and event.registration_fee is not None:
        unit_fee = float(event.registration_fee)
    elif ticket_count > 0:
        unit_fee = float(registration.amount) / ticket_count
    else:
        unit_fee = float(registration.amount)

    attendee_list = []
    p1_age = responses.get('Age') or responses.get('age') or responses.get('Age Category') or responses.get('age_category') or '-'
    p1_gender = to_proper_case(responses.get('Gender') or responses.get('gender') or '-')
    p1_name = f"{to_proper_case(customer.name)} (Primary)"
    attendee_list.append({
        'index': 1,
        'name': p1_name,
        'age': p1_age,
        'gender': p1_gender,
        'type': 'Primary Attendee',
        'email': customer.email,
        'phone': customer.phone,
        'amount': unit_fee,
    })

    co_list = (
        responses.get('Co-Attendees (Person 2 to N)')
        or responses.get('co_attendees')
        or responses.get('co_attendee_list')
        or []
    )
    if isinstance(co_list, list):
        for idx, item in enumerate(co_list, start=2):
            if isinstance(item, dict):
                c_name = to_proper_case(item.get('name') or item.get('full_name') or f"Attendee #{idx}")
                c_age = item.get('age') or item.get('age_category') or item.get('Age') or '-'
                c_gender = to_proper_case(item.get('gender') or item.get('Gender') or '-')
                attendee_list.append({
                    'index': idx,
                    'name': c_name,
                    'age': c_age,
                    'gender': c_gender,
                    'type': f'Co-Attendee #{idx}',
                    'email': '-',
                    'phone': '-',
                    'amount': unit_fee,
                })

    for idx in range(len(attendee_list) + 1, ticket_count + 1):
        raw_name = responses.get(f'person_{idx}_name') or f"Attendee #{idx}"
        c_name = to_proper_case(raw_name)
        c_age = responses.get(f'person_{idx}_age') or '-'
        c_gender = to_proper_case(responses.get(f'person_{idx}_gender') or '-')
        attendee_list.append({
            'index': idx,
            'name': c_name,
            'age': c_age,
            'gender': c_gender,
            'type': f'Co-Attendee #{idx}',
            'email': '-',
            'phone': '-',
            'amount': unit_fee,
        })

    subject = f"Registration Confirmed: {event.title} ({pass_code})"
    
    # Context with direct Web URLs (zero attachments)
    email_context = {
        'registration': registration,
        'customer': customer,
        'event': event,
        'order': order,
        'attendee': attendee,
        'pass_code': pass_code,
        'banner_src': banner_url,
        'qr_src': qr_url,
        'attendee_list': attendee_list,
        'ticket_count': max(ticket_count, len(attendee_list)),
        'unit_fee': unit_fee,
    }
    email_html = render_to_string('emails/registration_confirmed.html', email_context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=f"Hi {customer.name}, Your registration {registration.registration_code} for {event.title} is confirmed!",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[customer.email]
    )
    msg.attach_alternative(email_html, "text/html")
    status, error_msg = dispatch_email_message(msg)

    email_log = EmailLog.objects.create(
        tenant=event.tenant,
        recipient_email=customer.email,
        recipient_name=customer.name,
        subject=subject,
        body_html=email_html,
        event_type='REGISTRATION_COMPLETED',
        status=status,
        error_message=error_msg
    )

    log_audit_event(
        action='EMAIL_SENT',
        reference_id=registration.registration_code,
        details={'recipient': customer.email, 'subject': subject, 'email_log_id': email_log.id, 'status': status},
        tenant=event.tenant,
        actor='Nizhal Community'
    )
    return email_log

def send_payment_reminder_email(registration):
    """
    Sends payment reminder email with web-hosted banner (zero attachments).
    """
    customer = registration.customer
    event = registration.event
    order = getattr(registration, 'order', None)

    subject = f"Payment Reminder: Complete your booking for {event.title}"
    
    email_context = {
        'registration': registration,
        'customer': customer,
        'event': event,
        'order': order,
        'banner_src': BANNER_WEB_URL,
    }
    email_html = render_to_string('emails/payment_reminder.html', email_context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=f"Hi {customer.name}, Complete your UPI payment for {event.title}.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[customer.email]
    )
    msg.attach_alternative(email_html, "text/html")
    status, error_msg = dispatch_email_message(msg)

    return EmailLog.objects.create(
        tenant=event.tenant,
        recipient_email=customer.email,
        recipient_name=customer.name,
        subject=subject,
        body_html=email_html,
        event_type='PAYMENT_REMINDER',
        status=status,
        error_message=error_msg
    )

def send_payment_under_review_email(registration):
    """
    Sends payment proof received / under review email with web-hosted banner (zero attachments).
    """
    customer = registration.customer
    event = registration.event
    order = getattr(registration, 'order', None)

    subject = f"Payment Proof Received: {event.title}"
    
    email_context = {
        'registration': registration,
        'customer': customer,
        'event': event,
        'order': order,
        'banner_src': BANNER_WEB_URL,
    }
    email_html = render_to_string('emails/payment_under_review.html', email_context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=f"Hi {customer.name}, We have received your payment proof for {event.title}.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[customer.email]
    )
    msg.attach_alternative(email_html, "text/html")
    status, error_msg = dispatch_email_message(msg)

    return EmailLog.objects.create(
        tenant=event.tenant,
        recipient_email=customer.email,
        recipient_name=customer.name,
        subject=subject,
        body_html=email_html,
        event_type='PAYMENT_PROOF_SUBMITTED',
        status=status,
        error_message=error_msg
    )

def send_payment_rejected_email(registration, reason='Rejected by Admin'):
    """
    Sends payment verification failed email when a coordinator marks a transaction as rejected / not received.
    Provides direct action links to re-upload payment proof or register afresh.
    """
    reason = str(reason).strip() if reason and str(reason).strip() else 'Rejected by Admin'
    customer = registration.customer
    event = registration.event
    order = getattr(registration, 'order', None)
    order_code = order.order_code if order else registration.registration_code

    subject = f"Payment Status (Not Received): {event.title} ({order_code})"

    responses = registration.form_responses or {}
    def to_proper_case(val):
        if not val or str(val).strip() in ('-', '', 'None'):
            return '-'
        return str(val).strip().title()

    raw_tc = responses.get('Ticket Count') or responses.get('ticket_count') or 1
    try:
        ticket_count = int(raw_tc)
    except (ValueError, TypeError):
        ticket_count = 1

    attendee_list = []
    p1_age = responses.get('Age') or responses.get('age') or responses.get('Age Category') or responses.get('age_category') or '-'
    p1_gender = to_proper_case(responses.get('Gender') or responses.get('gender') or '-')
    p1_name = f"{to_proper_case(customer.name)} (Primary)"
    attendee_list.append({
        'index': 1,
        'name': p1_name,
        'age': p1_age,
        'gender': p1_gender,
        'type': 'Primary Attendee',
    })

    co_list = (
        responses.get('Co-Attendees (Person 2 to N)')
        or responses.get('co_attendees')
        or responses.get('co_attendee_list')
        or []
    )
    if isinstance(co_list, list):
        for idx, item in enumerate(co_list, start=2):
            if isinstance(item, dict):
                c_name = to_proper_case(item.get('name') or item.get('full_name') or f"Attendee #{idx}")
                c_age = item.get('age') or item.get('age_category') or item.get('Age') or '-'
                c_gender = to_proper_case(item.get('gender') or item.get('Gender') or '-')
                attendee_list.append({
                    'index': idx,
                    'name': c_name,
                    'age': c_age,
                    'gender': c_gender,
                    'type': f'Co-Attendee #{idx}',
                })

    for idx in range(len(attendee_list) + 1, ticket_count + 1):
        raw_name = responses.get(f'person_{idx}_name') or f"Attendee #{idx}"
        c_name = to_proper_case(raw_name)
        c_age = responses.get(f'person_{idx}_age') or '-'
        c_gender = to_proper_case(responses.get(f'person_{idx}_gender') or '-')
        attendee_list.append({
            'index': idx,
            'name': c_name,
            'age': c_age,
            'gender': c_gender,
            'type': f'Co-Attendee #{idx}',
        })

    email_context = {
        'registration': registration,
        'customer': customer,
        'event': event,
        'order': order,
        'order_code': order_code,
        'reason': reason,
        'banner_src': BANNER_WEB_URL,
        'ticket_count': max(ticket_count, len(attendee_list)),
        'attendee_list': attendee_list,
    }
    email_html = render_to_string('emails/payment_rejected.html', email_context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=f"Hi {customer.name}, your payment verification for order {order_code} ({event.title}) could not be completed. Please visit https://admin-nizhal-community.vercel.app/pay/{order_code}/ to re-upload your payment proof or submit a new registration.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[customer.email]
    )
    msg.attach_alternative(email_html, "text/html")
    status, error_msg = dispatch_email_message(msg)

    email_log = EmailLog.objects.create(
        tenant=event.tenant,
        recipient_email=customer.email,
        recipient_name=customer.name,
        subject=subject,
        body_html=email_html,
        event_type='PAYMENT_REJECTED',
        status=status,
        error_message=error_msg
    )

    log_audit_event(
        action='EMAIL_SENT',
        reference_id=order_code,
        details={'recipient': customer.email, 'subject': subject, 'email_log_id': email_log.id, 'status': status, 'type': 'PAYMENT_REJECTED'},
        tenant=event.tenant,
        actor='Nizhal Community'
    )
    return email_log

def send_order_created_email(registration):
    """
    Sends order placed / payment pending email immediately after user files the form.
    Contains order code, payment link, amount, attendee count, and UPI details.
    """
    customer = registration.customer
    event = registration.event
    order = getattr(registration, 'order', None)
    
    order_code = order.order_code if order else registration.registration_code
    subject = f"Payment Proof Received: {event.title} ({order_code})"

    responses = registration.form_responses or {}
    def to_proper_case(val):
        if not val or str(val).strip() in ('-', '', 'None'):
            return '-'
        return str(val).strip().title()

    raw_tc = responses.get('Ticket Count') or responses.get('ticket_count') or 1
    try:
        ticket_count = int(raw_tc)
    except (ValueError, TypeError):
        ticket_count = 1

    attendee_list = []
    p1_age = responses.get('Age') or responses.get('age') or responses.get('Age Category') or responses.get('age_category') or '-'
    p1_gender = to_proper_case(responses.get('Gender') or responses.get('gender') or '-')
    p1_name = f"{to_proper_case(customer.name)} (Primary)"
    attendee_list.append({
        'index': 1,
        'name': p1_name,
        'age': p1_age,
        'gender': p1_gender,
        'type': 'Primary Attendee',
    })

    co_list = (
        responses.get('Co-Attendees (Person 2 to N)')
        or responses.get('co_attendees')
        or responses.get('co_attendee_list')
        or []
    )
    if isinstance(co_list, list):
        for idx, item in enumerate(co_list, start=2):
            if isinstance(item, dict):
                c_name = to_proper_case(item.get('name') or item.get('full_name') or f"Attendee #{idx}")
                c_age = item.get('age') or item.get('age_category') or item.get('Age') or '-'
                c_gender = to_proper_case(item.get('gender') or item.get('Gender') or '-')
                attendee_list.append({
                    'index': idx,
                    'name': c_name,
                    'age': c_age,
                    'gender': c_gender,
                    'type': f'Co-Attendee #{idx}',
                })

    for idx in range(len(attendee_list) + 1, ticket_count + 1):
        raw_name = responses.get(f'person_{idx}_name') or f"Attendee #{idx}"
        c_name = to_proper_case(raw_name)
        c_age = responses.get(f'person_{idx}_age') or '-'
        c_gender = to_proper_case(responses.get(f'person_{idx}_gender') or '-')
        attendee_list.append({
            'index': idx,
            'name': c_name,
            'age': c_age,
            'gender': c_gender,
            'type': f'Co-Attendee #{idx}',
        })

    email_context = {
        'registration': registration,
        'customer': customer,
        'event': event,
        'order': order,
        'order_code': order_code,
        'banner_src': BANNER_WEB_URL,
        'ticket_count': max(ticket_count, len(attendee_list)),
        'attendee_list': attendee_list,
    }
    email_html = render_to_string('emails/order_created.html', email_context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=f"Hi {customer.name}, we have received your payment proof for order {order_code} ({event.title}). Our team is reviewing your transaction and your official pass will be delivered upon approval.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[customer.email]
    )
    msg.attach_alternative(email_html, "text/html")
    status, error_msg = dispatch_email_message(msg)

    email_log = EmailLog.objects.create(
        tenant=event.tenant,
        recipient_email=customer.email,
        recipient_name=customer.name,
        subject=subject,
        body_html=email_html,
        event_type='REGISTRATION_CREATED',
        status=status,
        error_message=error_msg
    )

    log_audit_event(
        action='EMAIL_SENT',
        reference_id=order_code,
        details={'recipient': customer.email, 'subject': subject, 'email_log_id': email_log.id, 'status': status, 'type': 'ORDER_CREATED'},
        tenant=event.tenant,
        actor='Nizhal Community'
    )
    return email_log


def send_checkin_success_email(attendee):
    """
    Sends check-in confirmation & participation gratitude email when an attendee pass
    is successfully scanned and admitted at the event.
    """
    registration = attendee.registration
    customer = registration.customer
    event = registration.event
    order = getattr(registration, 'order', None)
    pass_code = attendee.pass_code

    banner_url = BANNER_WEB_URL
    qr_url = get_attendee_qr_web_url(pass_code)

    responses = registration.form_responses or {}
    def to_proper_case(val):
        if not val or str(val).strip() in ('-', '', 'None'):
            return '-'
        return str(val).strip().title()

    raw_tc = responses.get('Ticket Count') or responses.get('ticket_count') or 1
    try:
        ticket_count = int(raw_tc)
    except (ValueError, TypeError):
        ticket_count = 1

    if event and event.registration_fee is not None:
        unit_fee = float(event.registration_fee)
    elif ticket_count > 0:
        unit_fee = float(registration.amount) / ticket_count
    else:
        unit_fee = float(registration.amount)

    attendee_list = []
    p1_age = responses.get('Age') or responses.get('age') or responses.get('Age Category') or responses.get('age_category') or '-'
    p1_gender = to_proper_case(responses.get('Gender') or responses.get('gender') or '-')
    p1_name = f"{to_proper_case(customer.name)} (Primary)"
    attendee_list.append({
        'index': 1,
        'name': p1_name,
        'age': p1_age,
        'gender': p1_gender,
        'type': 'Primary Attendee',
        'email': customer.email,
        'phone': customer.phone,
        'amount': unit_fee,
    })

    co_list = (
        responses.get('Co-Attendees (Person 2 to N)')
        or responses.get('co_attendees')
        or responses.get('co_attendee_list')
        or []
    )
    if isinstance(co_list, list):
        for idx, item in enumerate(co_list, start=2):
            if isinstance(item, dict):
                c_name = to_proper_case(item.get('name') or item.get('full_name') or f"Attendee #{idx}")
                c_age = item.get('age') or item.get('age_category') or item.get('Age') or '-'
                c_gender = to_proper_case(item.get('gender') or item.get('Gender') or '-')
                attendee_list.append({
                    'index': idx,
                    'name': c_name,
                    'age': c_age,
                    'gender': c_gender,
                    'type': f'Co-Attendee #{idx}',
                    'email': '-',
                    'phone': '-',
                    'amount': unit_fee,
                })

    for idx in range(len(attendee_list) + 1, ticket_count + 1):
        raw_name = responses.get(f'person_{idx}_name') or f"Attendee #{idx}"
        c_name = to_proper_case(raw_name)
        c_age = responses.get(f'person_{idx}_age') or '-'
        c_gender = to_proper_case(responses.get(f'person_{idx}_gender') or '-')
        attendee_list.append({
            'index': idx,
            'name': c_name,
            'age': c_age,
            'gender': c_gender,
            'type': f'Co-Attendee #{idx}',
            'email': '-',
            'phone': '-',
            'amount': unit_fee,
        })

    # Count male and female
    male_count = sum(1 for a in attendee_list if 'male' in str(a.get('gender', '')).lower() and 'fe' not in str(a.get('gender', '')).lower())
    female_count = sum(1 for a in attendee_list if 'female' in str(a.get('gender', '')).lower())

    subject = f"Entry Confirmed: Welcome to {event.title}! (Thank you for your participation) • {pass_code}"
    
    email_context = {
        'registration': registration,
        'customer': customer,
        'event': event,
        'order': order,
        'attendee': attendee,
        'pass_code': pass_code,
        'banner_src': banner_url,
        'qr_src': qr_url,
        'attendee_list': attendee_list,
        'ticket_count': max(ticket_count, len(attendee_list)),
        'unit_fee': unit_fee,
        'male_count': male_count,
        'female_count': female_count,
    }
    email_html = render_to_string('emails/checkin_confirmed.html', email_context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=f"Hi {customer.name}, Thank you for your participation in {event.title}! Your check-in is confirmed for {max(ticket_count, len(attendee_list))} spot(s). We are thrilled to have you with us.",
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[customer.email]
    )
    msg.attach_alternative(email_html, "text/html")
    status, error_msg = dispatch_email_message(msg)

    email_log = EmailLog.objects.create(
        tenant=event.tenant,
        recipient_email=customer.email,
        recipient_name=customer.name,
        subject=subject,
        body_html=email_html,
        event_type='CHECKIN_COMPLETED',
        status=status,
        error_message=error_msg
    )

    log_audit_event(
        action='EMAIL_SENT',
        reference_id=pass_code,
        details={'recipient': customer.email, 'subject': subject, 'email_log_id': email_log.id, 'status': status, 'type': 'CHECKIN_COMPLETED'},
        tenant=event.tenant,
        actor='Nizhal Scanner'
    )
    return email_log


def get_nizhal_alert_addresses():
    """Returns (from_email, to_email) configured for Nizhal admin notifications."""
    nizhal_email = (
        getattr(settings, 'NIZHAL_NOTIFICATION_EMAIL', '')
        or getattr(settings, 'EMAIL_HOST_USER', '')
        or 'nizhalcommunity@gmail.com'
    ).strip() or 'nizhalcommunity@gmail.com'
    configured_from = (getattr(settings, 'DEFAULT_FROM_EMAIL', '') or '').strip()
    if not configured_from or configured_from == 'noreply@example.com':
        from_email = f"Nizhal Community <{nizhal_email}>"
    else:
        from_email = configured_from
    return from_email, nizhal_email


def get_admin_base_url(request=None):
    """Returns the admin dashboard base URL for links inside admin emails."""
    if request is not None and getattr(settings, 'DEBUG', False):
        host = request.get_host()
        if host and (host.startswith('127.0.0.1') or host.startswith('localhost')):
            return f"{request.scheme}://{host}"
    return getattr(settings, 'ADMIN_WEB_URL', 'https://admin.nizhalcommunity.in').rstrip('/')


def send_admin_transaction_alert_email(registration, verification=None, request=None):
    """
    Sends an admin alert email to Nizhal's mail ID from Nizhal's mail ID whenever
    a registration payment transaction is submitted for approval or decline.
    """
    customer = registration.customer
    event = registration.event
    order = getattr(registration, 'order', None)
    if verification is None and order is not None:
        verification = getattr(order, 'verification', None)

    order_code = order.order_code if order else registration.registration_code
    amount_val = order.amount if order else registration.amount
    from_email, nizhal_email = get_nizhal_alert_addresses()
    admin_base = get_admin_base_url(request=request)

    responses = registration.form_responses or {}
    raw_tc = responses.get('Ticket Count') or responses.get('ticket_count') or 1
    try:
        ticket_count = max(int(raw_tc), 1)
    except (ValueError, TypeError):
        ticket_count = 1

    approve_url = f"{admin_base}/dashboard/verification-queue/"
    decline_url = approve_url
    proof_url = ''
    if verification is not None:
        approve_token = build_verification_email_token(verification.id, order_code, 'APPROVE')
        decline_token = build_verification_email_token(verification.id, order_code, 'REJECT')
        approve_url = f"{admin_base}/dashboard/verification/email-action/{approve_token}/"
        decline_url = f"{admin_base}/dashboard/verification/email-action/{decline_token}/"
        evidence = getattr(verification, 'evidence', None)
        if evidence is not None and evidence.has_image:
            proof_token = build_verification_proof_token(evidence.id, order_code)
            proof_url = f"{admin_base}/dashboard/verification/email-proof/{proof_token}/"

    queue_url = f"{admin_base}/dashboard/verification-queue/"
    submitted_at = timezone.localtime(
        verification.created_at if verification and getattr(verification, 'created_at', None) else timezone.now()
    )

    subject = f"Transaction Review Required: ₹{amount_val:.0f} • {customer.name} ({order_code})"
    email_context = {
        'registration': registration,
        'customer': customer,
        'event': event,
        'order': order,
        'verification': verification,
        'order_code': order_code,
        'amount_val': amount_val,
        'ticket_count': ticket_count,
        'banner_src': BANNER_WEB_URL,
        'approve_url': approve_url,
        'decline_url': decline_url,
        'queue_url': queue_url,
        'proof_url': proof_url,
        'submitted_at': submitted_at,
    }
    email_html = render_to_string('emails/admin_transaction_alert.html', email_context)

    plain_body = (
        f"New registration payment awaits review for {event.title}.\n"
        f"Attendee: {customer.name} ({customer.email} | {customer.phone})\n"
        f"Order: {order_code} | Amount: ₹{amount_val}\n"
        f"Approve: {approve_url}\n"
        f"Decline: {decline_url}\n"
        f"Queue: {queue_url}"
    )

    msg = EmailMultiAlternatives(
        subject=subject,
        body=plain_body,
        from_email=from_email,
        to=[nizhal_email],
        reply_to=[customer.email] if customer.email else None,
    )
    msg.attach_alternative(email_html, "text/html")
    status, error_msg = dispatch_email_message(msg)

    email_log = EmailLog.objects.create(
        tenant=event.tenant,
        recipient_email=nizhal_email,
        recipient_name='Nizhal Community Admin',
        subject=subject,
        body_html=email_html,
        event_type='MANUAL_REVIEW_ALERT',
        status=status,
        error_message=error_msg,
    )

    log_audit_event(
        action='EMAIL_SENT',
        reference_id=order_code,
        details={
            'recipient': nizhal_email,
            'subject': subject,
            'email_log_id': email_log.id,
            'status': status,
            'type': 'MANUAL_REVIEW_ALERT',
        },
        tenant=event.tenant,
        actor='Nizhal Community',
    )
    return email_log

