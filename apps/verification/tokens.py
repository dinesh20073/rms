from django.core import signing

VERIFICATION_EMAIL_ACTION_SALT = 'verification-email-action'
VERIFICATION_EMAIL_PROOF_SALT = 'verification-email-proof'
VERIFICATION_EMAIL_MAX_AGE = 60 * 60 * 24 * 30  # 30 days
VALID_VERIFICATION_EMAIL_ACTIONS = ('APPROVE', 'REJECT', 'REVIEW')


def build_verification_email_token(verification_id, order_code, action):
    """Creates a signed URL-safe token for approving or declining a transaction from email."""
    if action not in VALID_VERIFICATION_EMAIL_ACTIONS:
        raise ValueError(f"Unsupported verification action: {action}")
    return signing.dumps(
        {'vid': verification_id, 'oid': order_code, 'action': action},
        salt=VERIFICATION_EMAIL_ACTION_SALT,
        compress=True,
    )


def build_verification_proof_token(evidence_id, order_code):
    """Creates a signed URL-safe token for viewing payment proof from an admin alert email."""
    return signing.dumps(
        {'eid': evidence_id, 'oid': order_code},
        salt=VERIFICATION_EMAIL_PROOF_SALT,
        compress=True,
    )


def parse_verification_action_token(token, max_age=VERIFICATION_EMAIL_MAX_AGE):
    """Validates and decodes a signed transaction approval/decline token."""
    payload = signing.loads(token, salt=VERIFICATION_EMAIL_ACTION_SALT, max_age=max_age)
    if not isinstance(payload, dict) or not payload.get('vid') or not payload.get('oid'):
        raise signing.BadSignature("Invalid verification action token")
    if payload.get('action') not in VALID_VERIFICATION_EMAIL_ACTIONS:
        raise signing.BadSignature("Unsupported action in token")
    return payload


def parse_verification_proof_token(token, max_age=VERIFICATION_EMAIL_MAX_AGE):
    """Validates and decodes a signed payment proof preview token."""
    payload = signing.loads(token, salt=VERIFICATION_EMAIL_PROOF_SALT, max_age=max_age)
    if not isinstance(payload, dict) or not payload.get('eid') or not payload.get('oid'):
        raise signing.BadSignature("Invalid proof token")
    return payload
