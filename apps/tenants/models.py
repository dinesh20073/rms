import secrets
from datetime import timedelta
from django.db import models
from django.contrib.auth.models import User
from django.utils import timezone

class Tenant(models.Model):
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True)
    domain = models.CharField(max_length=255, blank=True, null=True)
    logo = models.ImageField(upload_to='tenants/logos/', blank=True, null=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

class UserTenantRole(models.Model):
    # 3 Defined Access Rules
    ROLE_TYPE_1_LIMITED = 'LIMITED'   # Limited Access
    ROLE_TYPE_2_EDITOR = 'EDITOR'     # Partial Access
    ROLE_TYPE_3_ADMIN = 'ADMIN'       # Full Access

    ROLE_CHOICES = [
        (ROLE_TYPE_1_LIMITED, 'Limited Access'),
        (ROLE_TYPE_2_EDITOR, 'Partial Access'),
        (ROLE_TYPE_3_ADMIN, 'Full Access'),
        # Backward compatibility choices:
        ('OWNER', 'Owner'),
        ('MEMBER', 'Member'),
        ('REVIEWER', 'Reviewer'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='tenant_roles')
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='members')
    role = models.CharField(max_length=50, default=ROLE_TYPE_3_ADMIN, choices=ROLE_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'tenant')

    def __str__(self):
        return f"{self.user.username} ({self.role}) - {self.tenant.name}"

    @property
    def role_display_name(self):
        if self.role in ('ADMIN', 'OWNER'):
            return 'Full Access'
        elif self.role in ('EDITOR', 'MEMBER'):
            return 'Partial Access'
        elif self.role in ('LIMITED', 'REVIEWER'):
            return 'Limited Access'
        return self.role

class ApiKey(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='api_keys')
    name = models.CharField(max_length=100, default='Default Key')
    key = models.CharField(max_length=64, unique=True, db_index=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.key:
            self.key = f"ems_live_{secrets.token_hex(24)}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.tenant.name})"


class StaffInvitation(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='staff_invitations')
    email = models.EmailField(db_index=True)
    role = models.CharField(
        max_length=50,
        default=UserTenantRole.ROLE_TYPE_1_LIMITED,
        choices=UserTenantRole.ROLE_CHOICES,
    )
    token = models.CharField(max_length=64, unique=True, db_index=True)
    invited_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sent_staff_invitations',
    )
    is_accepted = models.BooleanField(default=False)
    accepted_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='accepted_staff_invitation',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = secrets.token_urlsafe(32)
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(days=7)
        super().save(*args, **kwargs)

    @property
    def is_expired(self):
        return timezone.now() > self.expires_at

    def __str__(self):
        status = 'Accepted' if self.is_accepted else ('Expired' if self.is_expired else 'Pending')
        return f"{self.email} ({self.role}) [{status}]"


class ActionApprovalRequest(models.Model):
    """
    Stores pending delete/destructive action requests submitted by Limited or Partial
    accounts. Every request log is deleted immediately once Approved or Rejected by an Admin.
    """
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name='approval_requests')
    requested_by = models.ForeignKey(User, on_delete=models.CASCADE, related_name='submitted_approval_requests')
    requester_role = models.CharField(max_length=50, default=UserTenantRole.ROLE_TYPE_1_LIMITED)
    action_type = models.CharField(max_length=64, db_index=True)
    title = models.CharField(max_length=255)
    details = models.TextField(blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.title} (by {self.requested_by.username})"
