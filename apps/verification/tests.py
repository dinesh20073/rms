import base64
import re
from decimal import Decimal
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.events.models import Event
from apps.notifications.models import EmailLog
from apps.payments.models import Order
from apps.registrations.models import Attendee, Customer, Registration
from apps.tenants.models import Tenant
from apps.verification.engine import VerificationEngine
from apps.verification.models import PaymentEvidence

PNG_1X1_DATA_URI = (
    'data:image/png;base64,'
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='
)


@override_settings(
    EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    EMAIL_HOST_USER='nizhalcommunity@gmail.com',
    EMAIL_HOST_PASSWORD='test-app-password',
    DEFAULT_FROM_EMAIL='Nizhal Community <nizhalcommunity@gmail.com>',
    ADMIN_WEB_URL='https://admin.nizhalcommunity.in',
)
class AdminTransactionEmailAlertTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(name='Nizhal Community', slug='nizhal-community-test')
        self.event = Event.objects.create(
            tenant=self.tenant,
            title='Dear December 2026',
            slug='dear-december-2026-test',
            registration_fee=Decimal('250.00'),
            currency='INR',
            upi_id='nizhal@upi',
            upi_name='Nizhal Community',
            status='OPEN',
        )
        self.client = Client()

    def _create_pending_order(self, name, email, phone, txn_id):
        customer = Customer.objects.create(tenant=self.tenant, name=name, email=email, phone=phone)
        registration = Registration.objects.create(
            event=self.event,
            customer=customer,
            amount=self.event.registration_fee,
            status='PENDING',
        )
        order = Order.objects.create(
            registration=registration,
            amount=self.event.registration_fee,
            currency='INR',
            status='PENDING',
        )
        evidence = PaymentEvidence.objects.create(order=order, image_base64=PNG_1X1_DATA_URI)
        mail.outbox.clear()
        verification = VerificationEngine.process_evidence(
            order,
            evidence,
            {'transaction_id': txn_id, 'amount': 250},
        )
        return customer, registration, order, verification

    def test_alert_sent_to_and_from_nizhal_and_approve_flow(self):
        customer, registration, order, verification = self._create_pending_order(
            'Aarav Kumar', 'aarav@example.com', '9876543210', 'UTR123456789'
        )

        self.assertEqual(len(mail.outbox), 1)
        alert = mail.outbox[0]
        self.assertIn('nizhalcommunity@gmail.com', alert.from_email)
        self.assertEqual(alert.to, ['nizhalcommunity@gmail.com'])
        self.assertIn(order.order_code, alert.subject)

        log = EmailLog.objects.filter(event_type='MANUAL_REVIEW_ALERT').first()
        self.assertIsNotNone(log)
        self.assertEqual(log.recipient_email, 'nizhalcommunity@gmail.com')

        html_body = alert.alternatives[0][0]
        self.assertNotIn('staff', html_body.lower())
        self.assertIn('Approve / Decline Transaction', html_body)
        self.assertIn('background-color: #2563eb', html_body)

        action_urls = re.findall(r'/dashboard/verification/email-action/[^/"]+/', html_body)
        proof_urls_in_email = re.findall(r'/dashboard/verification/email-proof/[^/"]+/', html_body)
        self.assertEqual(len(action_urls), 1)
        self.assertEqual(len(proof_urls_in_email), 0)
        self.assertNotIn('verification-queue', html_body)

        review_path = action_urls[0]

        # GET confirmation page renders both Approve and Decline buttons plus proof preview without mutating
        get_resp = self.client.get(review_path, HTTP_HOST='admin.nizhalcommunity.in')
        self.assertEqual(get_resp.status_code, 200)
        self.assertIn(b'Approve / Decline Transaction', get_resp.content)
        self.assertIn(b'Approve Transaction', get_resp.content)
        self.assertIn(b'Decline Transaction', get_resp.content)
        self.assertNotIn(b'staff', get_resp.content.lower())

        page_html = get_resp.content.decode('utf-8')
        proof_urls = re.findall(r'/dashboard/verification/email-proof/[^/"]+/', page_html)
        self.assertGreaterEqual(len(proof_urls), 1)
        proof_resp = self.client.get(proof_urls[0], HTTP_HOST='admin.nizhalcommunity.in')
        self.assertEqual(proof_resp.status_code, 200)
        self.assertEqual(proof_resp['Content-Type'], 'image/png')

        verification.refresh_from_db()
        self.assertEqual(verification.decision, 'MANUAL_REVIEW')

        # POST Approve completes registration and emails pass to attendee
        mail.outbox.clear()
        post_resp = self.client.post(
            review_path,
            {'action': 'APPROVE', 'notes': 'Verified in statement'},
            HTTP_HOST='admin.nizhalcommunity.in',
        )
        self.assertEqual(post_resp.status_code, 200)
        self.assertIn(b'Transaction Approved', post_resp.content)

        verification.refresh_from_db()
        order.refresh_from_db()
        registration.refresh_from_db()
        self.assertEqual(verification.decision, 'MANUAL_APPROVED')
        self.assertEqual(order.status, 'VERIFIED')
        self.assertEqual(registration.status, 'COMPLETED')
        self.assertTrue(Attendee.objects.filter(registration=registration).exists())
        self.assertTrue(any(m.to == [customer.email] for m in mail.outbox))

        # Subsequent open reports Already Reviewed
        reopen_resp = self.client.get(review_path, HTTP_HOST='admin.nizhalcommunity.in')
        self.assertEqual(reopen_resp.status_code, 200)
        self.assertIn(b'Already Reviewed', reopen_resp.content)

    def test_decline_flow_and_invalid_token_handling(self):
        customer, registration, order, verification = self._create_pending_order(
            'Meera Nair', 'meera@example.com', '9876500000', 'UTR999888777'
        )
        html_body = mail.outbox[0].alternatives[0][0]
        action_urls = re.findall(r'/dashboard/verification/email-action/[^/"]+/', html_body)
        self.assertEqual(len(action_urls), 1)
        review_path = action_urls[0]

        get_resp = self.client.get(review_path, HTTP_HOST='admin.nizhalcommunity.in')
        self.assertEqual(get_resp.status_code, 200)
        self.assertIn(b'Decline Transaction', get_resp.content)

        mail.outbox.clear()
        post_resp = self.client.post(
            review_path,
            {'action': 'REJECT', 'notes': 'Amount not credited'},
            HTTP_HOST='admin.nizhalcommunity.in',
        )
        self.assertEqual(post_resp.status_code, 200)
        self.assertIn(b'Transaction Declined', post_resp.content)

        verification.refresh_from_db()
        order.refresh_from_db()
        registration.refresh_from_db()
        self.assertEqual(verification.decision, 'REJECTED')
        self.assertEqual(order.status, 'FAILED')
        self.assertEqual(registration.status, 'FAILED')
        self.assertTrue(any(m.to == [customer.email] for m in mail.outbox))

        bad_resp = self.client.get(
            '/dashboard/verification/email-action/invalid-token-123/',
            HTTP_HOST='admin.nizhalcommunity.in',
        )
        self.assertEqual(bad_resp.status_code, 200)
        self.assertIn(b'Invalid Review Link', bad_resp.content)

    def test_upload_proof_view_triggers_nizhal_alert_email(self):
        customer = Customer.objects.create(
            tenant=self.tenant,
            name='Riya Menon',
            email='riya@example.com',
            phone='9876501111',
        )
        registration = Registration.objects.create(
            event=self.event,
            customer=customer,
            amount=self.event.registration_fee,
            status='PENDING',
        )
        order = Order.objects.create(
            registration=registration,
            amount=self.event.registration_fee,
            currency='INR',
            status='PENDING',
        )
        png_bytes = base64.b64decode(PNG_1X1_DATA_URI.split(',', 1)[1])
        proof_file = SimpleUploadedFile('receipt.png', png_bytes, content_type='image/png')

        mail.outbox.clear()
        resp = self.client.post(
            f'/pay/{order.order_code}/proof/',
            {'screenshot': proof_file},
            HTTP_HOST='nizhalcommunity.in',
        )
        self.assertEqual(resp.status_code, 302)

        admin_alerts = [m for m in mail.outbox if m.to == ['nizhalcommunity@gmail.com']]
        customer_emails = [m for m in mail.outbox if m.to == [customer.email]]
        self.assertEqual(len(admin_alerts), 1)
        self.assertEqual(len(customer_emails), 1)
        self.assertEqual(admin_alerts[0].from_email, 'Nizhal Community <nizhalcommunity@gmail.com>')
        self.assertIn(order.order_code, admin_alerts[0].subject)
        self.assertTrue(
            EmailLog.objects.filter(
                event_type='MANUAL_REVIEW_ALERT',
                recipient_email='nizhalcommunity@gmail.com',
                status='SENT',
            ).exists()
        )
