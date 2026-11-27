import secrets
from django.db import models
from django.contrib.auth.models import User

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
    # 3 Defined Access Rules / Role Types
    ROLE_TYPE_1_LIMITED = 'LIMITED'   # Type 1: Limited Access (View all, Payments & QR Scanner only)
    ROLE_TYPE_2_EDITOR = 'EDITOR'     # Type 2: Editor (Type 1 + Forms & Memories)
    ROLE_TYPE_3_ADMIN = 'ADMIN'       # Type 3: Full Control (Admin + Account Management)

    ROLE_CHOICES = [
        (ROLE_TYPE_1_LIMITED, 'Type 1: Limited Access'),
        (ROLE_TYPE_2_EDITOR, 'Type 2: Editor'),
        (ROLE_TYPE_3_ADMIN, 'Type 3: Full Control (Admin)'),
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
            return 'Type 3: Full Control (Admin)'
        elif self.role in ('EDITOR', 'MEMBER'):
            return 'Type 2: Editor'
        elif self.role in ('LIMITED', 'REVIEWER'):
            return 'Type 1: Limited Access'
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
