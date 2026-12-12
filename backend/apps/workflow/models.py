import secrets

from django.db import models
from django.db.models import Q
from django.utils import timezone


class WorkflowStatus(models.TextChoices):
    AWAITING_SIGNATURE = 'AWAITING_SIGNATURE', 'Awaiting wallet signature'
    PREPARED = 'PREPARED', 'Prepared'
    PENDING = 'PENDING', 'Transaction pending'
    CONFIRMED = 'CONFIRMED', 'Confirmed'
    FAILED = 'FAILED', 'Failed'
    REVOKED = 'REVOKED', 'Revoked'


def new_opaque_reference():
    return secrets.token_hex(32)


class WillWorkflowRegistration(models.Model):
    will = models.OneToOneField(
        'wills.Will',
        on_delete=models.PROTECT,
        related_name='workflow_registration',
    )
    will_ref = models.CharField(max_length=64, unique=True)
    integrity_commitment = models.CharField(max_length=64)
    finalized_version = models.PositiveIntegerField()
    owner_address = models.CharField(max_length=42, blank=True)
    status = models.CharField(
        max_length=24,
        choices=WorkflowStatus.choices,
        default=WorkflowStatus.AWAITING_SIGNATURE,
        db_index=True,
    )
    transaction_hash = models.CharField(max_length=66, blank=True)
    block_number = models.PositiveBigIntegerField(null=True, blank=True)
    confirmations = models.PositiveIntegerField(default=0)
    encrypted_raw_transaction = models.TextField(blank=True)
    last_error_code = models.CharField(max_length=64, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(finalized_version__gt=0),
                name='workflow_will_version_positive',
            ),
        ]
        indexes = [
            models.Index(fields=('status', 'updated_at'), name='workflow_will_status_idx'),
        ]


class CaseWorkflow(models.Model):
    case = models.OneToOneField(
        'verification.VerificationCase',
        on_delete=models.PROTECT,
        related_name='blockchain_workflow',
    )
    case_ref = models.CharField(max_length=64, unique=True, default=new_opaque_reference)
    witness_set_hash = models.CharField(max_length=64, blank=True)
    witness_count = models.PositiveIntegerField(default=0)
    witness_set_frozen_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=24,
        choices=WorkflowStatus.choices,
        default=WorkflowStatus.PREPARED,
        db_index=True,
    )
    lawyer_address = models.CharField(max_length=42, blank=True)
    transaction_hash = models.CharField(max_length=66, blank=True)
    block_number = models.PositiveBigIntegerField(null=True, blank=True)
    confirmations = models.PositiveIntegerField(default=0)
    encrypted_raw_transaction = models.TextField(blank=True)
    last_error_code = models.CharField(max_length=64, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=('status', 'updated_at'), name='workflow_case_status_idx'),
        ]


class WitnessWorkflowConfirmation(models.Model):
    confirmation = models.OneToOneField(
        'verification.CaseWitnessConfirmation',
        on_delete=models.PROTECT,
        related_name='blockchain_workflow',
    )
    status = models.CharField(
        max_length=24,
        choices=WorkflowStatus.choices,
        default=WorkflowStatus.PREPARED,
        db_index=True,
    )
    witness_address = models.CharField(max_length=42, blank=True)
    statement = models.TextField(blank=True)
    transaction_hash = models.CharField(max_length=66, blank=True)
    block_number = models.PositiveBigIntegerField(null=True, blank=True)
    confirmations = models.PositiveIntegerField(default=0)
    encrypted_raw_transaction = models.TextField(blank=True)
    last_error_code = models.CharField(max_length=64, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class BeneficiaryReleaseWorkflow(models.Model):
    beneficiary_ref = models.CharField(max_length=64, unique=True, default=new_opaque_reference)
    case = models.ForeignKey(
        'verification.VerificationCase',
        on_delete=models.PROTECT,
        related_name='blockchain_release_workflows',
    )
    beneficiary = models.ForeignKey(
        'beneficiaries.WillBeneficiary',
        on_delete=models.PROTECT,
        related_name='blockchain_release_workflows',
    )
    entry_scope_hash = models.CharField(max_length=64)
    scope_salt = models.CharField(max_length=64)
    status = models.CharField(
        max_length=24,
        choices=WorkflowStatus.choices,
        default=WorkflowStatus.PREPARED,
        db_index=True,
    )
    lawyer_address = models.CharField(max_length=42, blank=True)
    transaction_hash = models.CharField(max_length=66, blank=True)
    block_number = models.PositiveBigIntegerField(null=True, blank=True)
    confirmations = models.PositiveIntegerField(default=0)
    encrypted_raw_transaction = models.TextField(blank=True)
    last_error_code = models.CharField(max_length=64, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    release = models.OneToOneField(
        'verification.BeneficiaryRelease',
        on_delete=models.PROTECT,
        related_name='blockchain_workflow',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('case', 'beneficiary'),
                name='workflow_case_beneficiary_unique',
            ),
        ]
        indexes = [
            models.Index(fields=('status', 'updated_at'), name='workflow_release_status_idx'),
        ]


class BeneficiaryReleaseRevocation(models.Model):
    release_workflow = models.OneToOneField(
        BeneficiaryReleaseWorkflow,
        on_delete=models.PROTECT,
        related_name='revocation',
    )
    status = models.CharField(
        max_length=24,
        choices=WorkflowStatus.choices,
        default=WorkflowStatus.PREPARED,
        db_index=True,
    )
    actor_address = models.CharField(max_length=42, blank=True)
    emergency = models.BooleanField(default=False)
    transaction_hash = models.CharField(max_length=66, blank=True)
    block_number = models.PositiveBigIntegerField(null=True, blank=True)
    confirmations = models.PositiveIntegerField(default=0)
    encrypted_raw_transaction = models.TextField(blank=True)
    last_error_code = models.CharField(max_length=64, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class WorkflowAdminOperation(models.Model):
    status = models.CharField(
        max_length=24,
        choices=WorkflowStatus.choices,
        default=WorkflowStatus.PREPARED,
        db_index=True,
    )
    paused = models.BooleanField(default=False)
    administrator_address = models.CharField(max_length=42, blank=True)
    transaction_hash = models.CharField(max_length=66, blank=True)
    block_number = models.PositiveBigIntegerField(null=True, blank=True)
    confirmations = models.PositiveIntegerField(default=0)
    encrypted_raw_transaction = models.TextField(blank=True)
    last_error_code = models.CharField(max_length=64, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
