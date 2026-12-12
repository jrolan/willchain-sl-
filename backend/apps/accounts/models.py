import hashlib
import secrets
from datetime import timedelta

from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models
from django.utils import timezone

from .managers import UserManager


class User(AbstractBaseUser, PermissionsMixin):
	class Role(models.TextChoices):
		OWNER = 'OWNER', 'Will Owner'
		MEMBER = 'MEMBER', 'Member'
		WITNESS = 'WITNESS', 'Witness'
		BENEFICIARY = 'BENEFICIARY', 'Beneficiary'
		LAWYER_VERIFIER = 'LAWYER_VERIFIER', 'Lawyer/Authorized Verifier'
		ADMINISTRATOR = 'ADMINISTRATOR', 'System Administrator'

	class AccountStatus(models.TextChoices):
		PENDING_VERIFICATION = 'PENDING_VERIFICATION', 'Pending verification'
		ACTIVE = 'ACTIVE', 'Active'
		INACTIVE = 'INACTIVE', 'Inactive'
		SUSPENDED = 'SUSPENDED', 'Suspended'

	email = models.EmailField(unique=True)
	first_name = models.CharField(max_length=150)
	last_name = models.CharField(max_length=150)
	phone_number = models.CharField(max_length=30, blank=True)
	avatar = models.ImageField(upload_to='avatars/', blank=True, null=True)
	google_sub = models.CharField(max_length=255, blank=True, null=True, unique=True, db_index=True)
	role = models.CharField(max_length=32, choices=Role.choices, default=Role.OWNER, db_index=True)
	account_status = models.CharField(
		max_length=32,
		choices=AccountStatus.choices,
		default=AccountStatus.PENDING_VERIFICATION,
		db_index=True,
	)
	email_verified = models.BooleanField(default=False)
	is_staff = models.BooleanField(default=False)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	USERNAME_FIELD = 'email'
	REQUIRED_FIELDS = []

	objects = UserManager()

	@property
	def is_active(self):
		return self.account_status == self.AccountStatus.ACTIVE

	def __str__(self):
		return self.email


class WalletIdentity(models.Model):
	class WalletType(models.TextChoices):
		EOA = 'EOA', 'Externally owned account'
		ERC1271 = 'ERC1271', 'ERC-1271 smart-contract wallet'

	user = models.ForeignKey(
		User,
		on_delete=models.CASCADE,
		related_name='wallet_identities',
	)
	address = models.CharField(max_length=42, db_index=True)
	chain_id = models.PositiveBigIntegerField(null=True, blank=True)
	wallet_type = models.CharField(max_length=16, choices=WalletType.choices)
	is_active = models.BooleanField(default=True, db_index=True)
	verified_at = models.DateTimeField()
	revoked_at = models.DateTimeField(null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)

	class Meta:
		constraints = [
			models.UniqueConstraint(
				fields=['user'],
				condition=models.Q(is_active=True),
				name='accounts_one_active_wallet_per_user',
			),
			models.UniqueConstraint(
				fields=['address'],
				condition=models.Q(is_active=True, wallet_type='EOA'),
				name='accounts_unique_active_eoa_address',
			),
			models.UniqueConstraint(
				fields=['chain_id', 'address'],
				condition=models.Q(is_active=True, wallet_type='ERC1271'),
				name='accounts_unique_active_contract_wallet',
			),
		]

	def save(self, *args, **kwargs):
		if self.address:
			self.address = self.address.lower()
		super().save(*args, **kwargs)

	def __str__(self):
		return f'{self.address} ({self.wallet_type})'


class WalletChallenge(models.Model):
	class Purpose(models.TextChoices):
		LINK = 'LINK', 'Link wallet'
		REPLACE = 'REPLACE', 'Replace wallet'
		UNLINK = 'UNLINK', 'Unlink wallet'

	user = models.ForeignKey(
		User,
		on_delete=models.CASCADE,
		related_name='wallet_challenges',
	)
	address = models.CharField(max_length=42)
	chain_id = models.PositiveBigIntegerField()
	domain = models.CharField(max_length=255)
	uri = models.CharField(max_length=2048)
	purpose = models.CharField(max_length=16, choices=Purpose.choices)
	nonce_hash = models.CharField(max_length=64, unique=True)
	message = models.TextField()
	expires_at = models.DateTimeField(db_index=True)
	consumed_at = models.DateTimeField(null=True, blank=True)
	created_at = models.DateTimeField(auto_now_add=True)

	class Meta:
		indexes = [
			models.Index(fields=['user', 'purpose', 'consumed_at'], name='accounts_wc_user_purpose_idx'),
			models.Index(fields=['address', 'expires_at'], name='accounts_wc_address_exp_idx'),
		]

	@staticmethod
	def hash_nonce(nonce):
		return hashlib.sha256(nonce.encode('utf-8')).hexdigest()

	def save(self, *args, **kwargs):
		if self.address:
			self.address = self.address.lower()
		super().save(*args, **kwargs)


class WalletRecoveryRequest(models.Model):
	class Status(models.TextChoices):
		PENDING = 'PENDING', 'Pending identity review'
		APPROVED = 'APPROVED', 'Approved'
		REJECTED = 'REJECTED', 'Rejected'
		CANCELLED = 'CANCELLED', 'Cancelled'
		COMPLETED = 'COMPLETED', 'Completed'

	user = models.ForeignKey(
		User,
		on_delete=models.CASCADE,
		related_name='wallet_recovery_requests',
	)
	requested_address = models.CharField(max_length=42)
	reason = models.TextField(blank=True)
	status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
	requested_at = models.DateTimeField(auto_now_add=True)
	eligible_at = models.DateTimeField(db_index=True)
	reviewed_by = models.ForeignKey(
		User,
		on_delete=models.SET_NULL,
		null=True,
		blank=True,
		related_name='reviewed_wallet_recovery_requests',
	)
	reviewed_at = models.DateTimeField(null=True, blank=True)
	completed_at = models.DateTimeField(null=True, blank=True)
	review_notes = models.TextField(blank=True)

	class Meta:
		indexes = [
			models.Index(fields=['user', 'status'], name='accounts_wrr_user_status_idx'),
		]
		constraints = [
			models.UniqueConstraint(
				fields=['user'],
				condition=models.Q(status__in=['PENDING', 'APPROVED']),
				name='accounts_one_active_wallet_recovery',
			),
		]

	def save(self, *args, **kwargs):
		if self.requested_address:
			self.requested_address = self.requested_address.lower()
		super().save(*args, **kwargs)


class Invitation(models.Model):
	class Status(models.TextChoices):
		PENDING = 'PENDING', 'Pending'
		ACCEPTED = 'ACCEPTED', 'Accepted'
		EXPIRED = 'EXPIRED', 'Expired'
		REVOKED = 'REVOKED', 'Revoked'

	class RoleChoices(models.TextChoices):
		WITNESS = 'WITNESS', 'Witness'
		BENEFICIARY = 'BENEFICIARY', 'Beneficiary'
		LAWYER_VERIFIER = 'LAWYER_VERIFIER', 'Lawyer/Authorized Verifier'

	inviter = models.ForeignKey(
		User,
		on_delete=models.CASCADE,
		related_name='sent_invitations',
	)
	accepted_user = models.ForeignKey(
		User,
		on_delete=models.SET_NULL,
		null=True,
		blank=True,
		related_name='accepted_invitations',
	)
	will = models.ForeignKey(
		'wills.Will',
		on_delete=models.CASCADE,
		null=True,
		blank=True,
		related_name='collaborator_invitations',
	)
	email = models.EmailField(db_index=True)
	first_name = models.CharField(max_length=150, blank=True)
	last_name = models.CharField(max_length=150, blank=True)
	role = models.CharField(max_length=32, choices=RoleChoices.choices)
	token_hash = models.CharField(max_length=64, unique=True, null=True, blank=True)
	status = models.CharField(max_length=32, choices=Status.choices, default=Status.PENDING, db_index=True)
	message = models.TextField(blank=True)
	expires_at = models.DateTimeField()
	created_at = models.DateTimeField(auto_now_add=True)
	updated_at = models.DateTimeField(auto_now=True)
	accepted_at = models.DateTimeField(null=True, blank=True)

	class Meta:
		ordering = ('-created_at',)
		indexes = [
			models.Index(fields=['email', 'status'], name='accounts_in_email_0582fe_idx'),
			models.Index(fields=['token_hash', 'status'], name='accounts_in_token_a8bcde_idx'),
		]

	@staticmethod
	def generate_token():
		return secrets.token_urlsafe(32)

	@staticmethod
	def hash_token(raw_token):
		return hashlib.sha256(raw_token.encode('utf-8')).hexdigest()

	def set_token(self, raw_token):
		self.token_hash = self.hash_token(raw_token)
		if self.pk:
			self.save(update_fields=['token_hash', 'updated_at'])

	def is_valid(self):
		return self.status == self.Status.PENDING and self.expires_at > timezone.now()

	def save(self, *args, **kwargs):
		if not self.expires_at:
			self.expires_at = timezone.now() + timedelta(days=7)
		super().save(*args, **kwargs)

	def __str__(self):
		return f'{self.role} invitation to {self.email} from {self.inviter.email}'
