import io
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from urllib.parse import parse_qs, urlsplit
from PIL import Image

from unittest import skipUnless
from unittest.mock import patch
from eth_account import Account
from eth_account.messages import defunct_hash_message, encode_defunct
from web3 import Web3 as RealWeb3

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework import status
from rest_framework.test import APIClient, APITransactionTestCase, APITestCase

from apps.audit.models import AuditEvent
from apps.wills.models import Will
from .services import verify_google_id_token, verify_wallet_signature
from .models import Invitation, User, WalletChallenge, WalletIdentity, WalletRecoveryRequest
from .permissions import IsOwner, IsTestator


def create_test_image(format='JPEG', size=(100, 100)):
	file = io.BytesIO()
	image = Image.new('RGB', size, color=(73, 109, 137))
	image.save(file, format=format)
	file.seek(0)
	return file


class AuthenticationApiTests(APITestCase):
	def active_user(self, **overrides):
		values = {
			'email': 'owner@example.com',
			'first_name': 'Will',
			'last_name': 'Owner',
			'password': 'Strong-password-123!',
			'account_status': User.AccountStatus.ACTIVE,
			'email_verified': True,
			'role': User.Role.OWNER,
		}
		values.update(overrides)
		password = values.pop('password')
		user = User.objects.create_user(password=password, **values)
		if user.role != User.Role.ADMINISTRATOR:
			address = f'0x{user.pk:040x}'
			WalletIdentity.objects.create(
				user=user,
				address=address,
				wallet_type=WalletIdentity.WalletType.EOA,
				verified_at=timezone.now(),
			)
		return user

	@staticmethod
	def patch_google_token(payload):
		return patch('apps.accounts.views.verify_google_id_token', return_value=payload)

	def test_google_token_verification_fails_closed_without_google_auth(self):
		with patch('apps.accounts.services.google_id_token', None), patch(
			'apps.accounts.services.google_requests', None
		):
			with self.assertRaises(ValueError):
				verify_google_id_token('unverified-token', 'client-123')

	# --- 1. REGISTRATION TESTS ---

	def test_registration_creates_pending_owner(self):
		response = self.client.post(
			reverse('accounts:register'),
			{
				'email': 'new@example.com',
				'first_name': 'New',
				'last_name': 'Owner',
				'password': 'Strong-password-123!',
				'password_confirmation': 'Strong-password-123!',
			},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_201_CREATED)
		user = User.objects.get(email='new@example.com')
		self.assertEqual(user.role, User.Role.OWNER)
		self.assertEqual(user.account_status, User.AccountStatus.PENDING_VERIFICATION)
		self.assertFalse(user.email_verified)
		self.assertFalse(user.is_active)
		self.assertEqual(len(mail.outbox), 1)
		self.assertIn('Verify your WillChain account', mail.outbox[0].subject)
		self.assertTrue(AuditEvent.objects.filter(event_type=AuditEvent.EventType.USER_REGISTERED).exists())

	def test_registration_rejects_duplicate_email(self):
		self.active_user(email='existing@example.com')
		response = self.client.post(
			reverse('accounts:register'),
			{
				'email': 'existing@example.com',
				'first_name': 'Duplicate',
				'last_name': 'User',
				'password': 'Strong-password-123!',
				'password_confirmation': 'Strong-password-123!',
			},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

	def test_registration_rejects_mismatched_password(self):
		response = self.client.post(
			reverse('accounts:register'),
			{
				'email': 'mismatch@example.com',
				'first_name': 'Mismatch',
				'last_name': 'User',
				'password': 'Strong-password-123!',
				'password_confirmation': 'Different-password-123!',
			},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

	def test_registration_cannot_choose_privileged_role(self):
		response = self.client.post(
			reverse('accounts:register'),
			{
				'email': 'lawyer@example.com',
				'first_name': 'Future',
				'last_name': 'Lawyer',
				'role': User.Role.ADMINISTRATOR,
				'password': 'Strong-password-123!',
				'password_confirmation': 'Strong-password-123!',
			},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_201_CREATED)
		self.assertEqual(User.objects.get(email='lawyer@example.com').role, User.Role.OWNER)

	# --- 2. LOGIN & JWT TESTS ---

	def test_active_user_can_login_and_receive_jwt(self):
		self.active_user()
		response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertIn('access', response.data['data'])
		self.assertEqual(response.data['data']['user']['email'], 'owner@example.com')
		self.assertIn('willchain_refresh', response.cookies)
		self.assertTrue(response.cookies['willchain_refresh']['httponly'])
		self.assertTrue(AuditEvent.objects.filter(event_type=AuditEvent.EventType.LOGIN_SUCCESS).exists())

	def test_login_fails_with_invalid_password(self):
		self.active_user()
		response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Wrong-password!'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertTrue(AuditEvent.objects.filter(event_type=AuditEvent.EventType.LOGIN_FAILED).exists())

	def test_unverified_account_cannot_login(self):
		self.active_user(email_verified=False, account_status=User.AccountStatus.PENDING_VERIFICATION)
		response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

	def test_suspended_account_cannot_login(self):
		self.active_user(account_status=User.AccountStatus.SUSPENDED)
		response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

	def test_google_login_registers_new_owner_pending_verification_without_jwt(self):
		with self.settings(GOOGLE_OAUTH2_CLIENT_ID='client-123'):
			with self.patch_google_token(
				{'sub': 'google-user-1', 'email': 'new-google-user@example.com', 'email_verified': True, 'given_name': 'New', 'family_name': 'User'}
			):
				response = self.client.post(
					reverse('accounts:google-login'),
					{'id_token': 'token-abc'},
					format='json',
				)

		self.assertEqual(response.status_code, status.HTTP_201_CREATED)
		user = User.objects.get(email='new-google-user@example.com')
		self.assertEqual(user.google_sub, 'google-user-1')
		self.assertEqual(user.role, User.Role.OWNER)
		self.assertEqual(user.account_status, User.AccountStatus.PENDING_VERIFICATION)
		self.assertFalse(user.email_verified)
		self.assertFalse(user.is_active)
		self.assertNotIn('access', response.data.get('data', {}))
		self.assertTrue(AuditEvent.objects.filter(event_type=AuditEvent.EventType.USER_REGISTERED, target_user=user).exists())

	def test_google_login_preserves_existing_account_role(self):
		user = self.active_user(email='lawyer-google@example.com', role=User.Role.LAWYER_VERIFIER)
		with self.settings(GOOGLE_OAUTH2_CLIENT_ID='client-123'):
			with self.patch_google_token(
				{'sub': 'google-lawyer-1', 'email': user.email, 'email_verified': True}
			):
				response = self.client.post(
					reverse('accounts:google-login'),
					{'id_token': 'token-lawyer'},
					format='json',
				)

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertEqual(response.data['data']['user']['role'], User.Role.LAWYER_VERIFIER)

	def test_google_login_rejects_unverified_email(self):
		with self.settings(GOOGLE_OAUTH2_CLIENT_ID='client-123'):
			with self.patch_google_token(
				{'sub': 'google-unverified', 'email': 'unverified@example.com', 'email_verified': False}
			):
				response = self.client.post(
					reverse('accounts:google-login'),
					{'id_token': 'token-unverified'},
					format='json',
				)

		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(User.objects.filter(email='unverified@example.com').exists())
		self.assertNotIn('access', response.data.get('data', {}))

	def test_google_login_rejects_conflicting_subject_link(self):
		linked = self.active_user(email='google-owner-one@example.com', google_sub='google-shared-sub')
		other = self.active_user(email='google-owner-two@example.com')
		with self.settings(GOOGLE_OAUTH2_CLIENT_ID='client-123'):
			with self.patch_google_token(
				{'sub': 'google-shared-sub', 'email': other.email, 'email_verified': True}
			):
				response = self.client.post(
					reverse('accounts:google-login'),
					{'id_token': 'token-shared-sub'},
					format='json',
				)

		self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
		other.refresh_from_db()
		self.assertIsNone(other.google_sub)
		self.assertEqual(linked.google_sub, 'google-shared-sub')
		self.assertNotIn('access', response.data.get('data', {}))

	def test_google_login_rejects_inactive_existing_account(self):
		user = self.active_user(
			email='inactive-google@example.com',
			account_status=User.AccountStatus.SUSPENDED,
		)
		with self.settings(GOOGLE_OAUTH2_CLIENT_ID='client-123'):
			with self.patch_google_token(
				{'sub': 'google-inactive', 'email': user.email, 'email_verified': True}
			):
				response = self.client.post(
					reverse('accounts:google-login'),
					{'id_token': 'token-inactive'},
					format='json',
				)

		self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
		user.refresh_from_db()
		self.assertFalse(user.google_sub)
		self.assertNotIn('access', response.data.get('data', {}))

	def test_google_link_binds_google_account_to_matching_local_user(self):
		user = self.active_user(email='linked@example.com')
		refresh = __import__('rest_framework_simplejwt.tokens', fromlist=['RefreshToken']).RefreshToken.for_user(user)
		self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {refresh.access_token}')

		with self.settings(GOOGLE_OAUTH2_CLIENT_ID='client-123'):
			with self.patch_google_token(
				{'sub': 'google-user-2', 'email': 'linked@example.com', 'email_verified': True, 'given_name': 'Linked', 'family_name': 'User'}
			):
				response = self.client.post(
					reverse('accounts:google-link'),
					{'id_token': 'token-xyz'},
					format='json',
				)

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		user.refresh_from_db()
		self.assertEqual(user.google_sub, 'google-user-2')

	# --- 3. REFRESH TOKEN & ROTATION TESTS ---

	def test_token_refresh_rotates_refresh_token(self):
		self.active_user()
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		refresh_cookie = login_response.cookies['willchain_refresh'].value
		csrf_cookie = login_response.cookies['csrftoken'].value

		self.client.cookies['willchain_refresh'] = refresh_cookie
		self.client.cookies['csrftoken'] = csrf_cookie
		refresh_response = self.client.post(
			reverse('accounts:token-refresh'),
			HTTP_X_CSRFTOKEN=csrf_cookie,
		)
		self.assertEqual(refresh_response.status_code, status.HTTP_200_OK)
		self.assertIn('access', refresh_response.data['data'])
		self.assertIn('willchain_refresh', refresh_response.cookies)
		new_refresh_cookie = refresh_response.cookies['willchain_refresh'].value
		self.assertNotEqual(refresh_cookie, new_refresh_cookie)

	def test_token_refresh_rejects_missing_cookie(self):
		response = self.client.post(reverse('accounts:token-refresh'))
		self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

	# --- 4. LOGOUT TESTS ---

	def test_logout_blacklists_refresh_token_and_clears_cookie(self):
		self.active_user()
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		access_token = login_response.data['data']['access']
		refresh_cookie = login_response.cookies['willchain_refresh'].value

		self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access_token}')
		self.client.cookies['willchain_refresh'] = refresh_cookie
		logout_response = self.client.post(reverse('accounts:logout'))

		self.assertEqual(logout_response.status_code, status.HTTP_204_NO_CONTENT)
		self.assertEqual(logout_response.cookies['willchain_refresh'].value, '')
		self.assertTrue(AuditEvent.objects.filter(event_type=AuditEvent.EventType.LOGOUT).exists())

	# --- 5. PROFILE & ME ENDPOINT TESTS ---

	def test_profile_requires_authentication(self):
		response = self.client.get(reverse('accounts:me'))
		self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

	def test_active_user_can_read_own_profile(self):
		self.active_user()
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")

		response = self.client.get(reverse('accounts:me'))
		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertEqual(response.data['data']['email'], 'owner@example.com')

	def test_profile_update_ignores_role_and_status_tampering(self):
		self.active_user()
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")

		response = self.client.patch(
			reverse('accounts:me'),
			{
				'first_name': 'Updated',
				'last_name': 'Name',
				'role': User.Role.ADMINISTRATOR,
				'account_status': User.AccountStatus.SUSPENDED,
			},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_200_OK)
		user = User.objects.get(email='owner@example.com')
		self.assertEqual(user.first_name, 'Updated')
		self.assertEqual(user.role, User.Role.OWNER)
		self.assertEqual(user.account_status, User.AccountStatus.ACTIVE)

	def test_profile_avatar_upload_accepts_valid_image(self):
		self.active_user()
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")

		img_io = create_test_image('JPEG')
		avatar = SimpleUploadedFile('profile.jpg', img_io.read(), content_type='image/jpeg')
		response = self.client.patch(
			reverse('accounts:me'),
			{'avatar': avatar},
			format='multipart',
		)
		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertIsNotNone(response.data['data']['avatar'])

	def test_profile_avatar_upload_rejects_non_image_extension(self):
		self.active_user()
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")

		bad_file = SimpleUploadedFile('exploit.svg', b'<svg><script>alert(1)</script></svg>', content_type='image/svg+xml')
		response = self.client.patch(
			reverse('accounts:me'),
			{'avatar': bad_file},
			format='multipart',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

	# --- 6. PASSWORD CHANGE TESTS ---

	def test_change_password_with_valid_credentials(self):
		self.active_user()
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")

		response = self.client.post(
			reverse('accounts:change-password'),
			{
				'current_password': 'Strong-password-123!',
				'new_password': 'Brand-new-password-456!',
				'new_password_confirmation': 'Brand-new-password-456!',
			},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_200_OK)
		user = User.objects.get(email='owner@example.com')
		self.assertTrue(user.check_password('Brand-new-password-456!'))
		self.assertTrue(AuditEvent.objects.filter(event_type=AuditEvent.EventType.PASSWORD_CHANGED).exists())

	def test_change_password_rejects_wrong_current_password(self):
		self.active_user()
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")

		response = self.client.post(
			reverse('accounts:change-password'),
			{
				'current_password': 'Incorrect-password-123!',
				'new_password': 'Brand-new-password-456!',
				'new_password_confirmation': 'Brand-new-password-456!',
			},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

	# --- 7. FORGOT & RESET PASSWORD (CRITICAL VULNERABILITY CHECK) ---

	def test_forgot_password_sends_email(self):
		self.active_user()
		mail.outbox = []
		response = self.client.post(
			reverse('accounts:forgot-password'),
			{'email': 'owner@example.com'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertEqual(len(mail.outbox), 1)
		self.assertIn('Reset your WillChain password', mail.outbox[0].subject)

	def test_reset_password_succeeds_with_valid_token(self):
		user = self.active_user()
		uid = urlsafe_base64_encode(force_bytes(user.pk))
		token = default_token_generator.make_token(user)

		response = self.client.post(
			reverse('accounts:reset-password'),
			{
				'uid': uid,
				'token': token,
				'new_password': 'New-reset-password-789!',
				'new_password_confirmation': 'New-reset-password-789!',
			},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_200_OK)
		user.refresh_from_db()
		self.assertTrue(user.check_password('New-reset-password-789!'))

	def test_reset_password_MUST_REJECT_invalid_or_fake_token(self):
		"""CRITICAL VULNERABILITY REGRESSION TEST: Fake token must be rejected!"""
		user = self.active_user()
		uid = urlsafe_base64_encode(force_bytes(user.pk))

		response = self.client.post(
			reverse('accounts:reset-password'),
			{
				'uid': uid,
				'token': 'completely-fake-unauthorized-token',
				'new_password': 'Hacked-password-123!',
				'new_password_confirmation': 'Hacked-password-123!',
			},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
		user.refresh_from_db()
		self.assertTrue(user.check_password('Strong-password-123!'))

	# --- 8. EMAIL VERIFICATION & REPLAY PROTECTION ---

	def test_email_verification_activates_account(self):
		user = self.active_user(email_verified=False, account_status=User.AccountStatus.PENDING_VERIFICATION)
		uid = urlsafe_base64_encode(force_bytes(user.pk))
		token = default_token_generator.make_token(user)

		response = self.client.post(
			reverse('accounts:verify-email'),
			{'uid': uid, 'token': token},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_200_OK)
		user.refresh_from_db()
		self.assertTrue(user.email_verified)
		self.assertEqual(user.account_status, User.AccountStatus.ACTIVE)
		self.assertTrue(user.is_active)

	def test_email_verification_rejects_replay_on_already_verified_account(self):
		user = self.active_user(email_verified=True, account_status=User.AccountStatus.ACTIVE)
		uid = urlsafe_base64_encode(force_bytes(user.pk))
		token = default_token_generator.make_token(user)

		response = self.client.post(
			reverse('accounts:verify-email'),
			{'uid': uid, 'token': token},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(response.data['error']['code'], 'ALREADY_VERIFIED')

	def test_email_verification_cannot_reactivate_suspended_account(self):
		user = self.active_user(email_verified=False, account_status=User.AccountStatus.SUSPENDED)
		uid = urlsafe_base64_encode(force_bytes(user.pk))
		token = default_token_generator.make_token(user)

		response = self.client.post(
			reverse('accounts:verify-email'),
			{'uid': uid, 'token': token},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
		user.refresh_from_db()
		self.assertEqual(user.account_status, User.AccountStatus.SUSPENDED)

	# --- 9. TESTATOR INVITATION WORKFLOW ---

	def test_testator_can_invite_witness(self):
		testator = self.active_user()
		will = Will.objects.create(owner=testator, title='Invitation Will', content={})
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")

		mail.outbox = []
		response = self.client.post(
			reverse('accounts:invitations'),
			{
				'email': 'witness@example.com',
				'first_name': 'Jane',
				'last_name': 'Witness',
				'role': Invitation.RoleChoices.WITNESS,
				'message': 'Please witness my digital will.',
				'will': will.pk,
			},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_201_CREATED)
		self.assertEqual(response.data['data']['email'], 'witness@example.com')
		self.assertEqual(response.data['data']['role'], 'WITNESS')
		self.assertEqual(response.data['data']['will'], will.pk)
		self.assertEqual(response.data['data']['will_title'], will.title)
		self.assertNotIn('token', response.data['data'])

		invitation = Invitation.objects.get(email='witness@example.com')
		self.assertEqual(invitation.inviter, testator)
		self.assertEqual(len(mail.outbox), 1)
		self.assertIn('Witness', mail.outbox[0].subject)
		sent_url = next(line for line in mail.outbox[0].body.splitlines() if '/invite/witness/' in line)
		sent_token = sent_url.rsplit('/', 1)[-1]
		self.assertEqual(invitation.token_hash, Invitation.hash_token(sent_token))
		self.assertTrue(AuditEvent.objects.filter(event_type=AuditEvent.EventType.INVITATION_SENT).exists())

	def test_witness_and_lawyer_invitation_roles_remain_bound_to_their_own_tokens(self):
		testator = self.active_user()
		will = Will.objects.create(owner=testator, title='Role-isolated Will', content={})
		self.client.force_authenticate(testator)
		mail.outbox = []
		invite_url = reverse('accounts:invitations')

		for email, role, role_label in (
			('separate-witness@example.test', Invitation.RoleChoices.WITNESS, 'Witness'),
			('separate-lawyer@example.test', Invitation.RoleChoices.LAWYER_VERIFIER, 'Lawyer/Authorized Verifier'),
		):
			response = self.client.post(
				invite_url,
				{'email': email, 'role': role, 'will': will.pk},
				format='json',
			)
			self.assertEqual(response.status_code, status.HTTP_201_CREATED)
			self.assertEqual(response.data['data']['role'], role)
			self.assertIn(role_label, mail.outbox[-1].subject)

		for invitation, sent_mail in zip(Invitation.objects.filter(will=will).order_by('email'), sorted(mail.outbox, key=lambda message: message.to[0])):
			token_url = next(line for line in sent_mail.body.splitlines() if '/invite/' in line)
			token = token_url.rsplit('/', 1)[-1]
			slug = 'lawyer' if invitation.role == Invitation.RoleChoices.LAWYER_VERIFIER else 'witness'
			detail = self.client.get(reverse('accounts:public-invitation', kwargs={'role_slug': slug, 'token': token}))
			self.assertEqual(detail.status_code, status.HTTP_200_OK)
			self.assertEqual(detail.data['data']['role'], invitation.role)

	@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
	def test_role_specific_links_return_locked_email_and_bind_role(self):
		owner = self.active_user(email='route-owner@example.test')
		will = Will.objects.create(owner=owner, title='Route-bound will', content={})
		for role, slug, email in (
			(Invitation.RoleChoices.LAWYER_VERIFIER, 'lawyer', 'route-lawyer@example.test'),
			(Invitation.RoleChoices.WITNESS, 'witness', 'route-witness@example.test'),
		):
			raw_token = Invitation.generate_token()
			invitation = Invitation.objects.create(
				inviter=owner, will=will, email=email, role=role,
				token_hash=Invitation.hash_token(raw_token),
			)
			url = reverse('accounts:public-invitation', kwargs={'role_slug': slug, 'token': raw_token})
			response = self.client.get(url)
			self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
			self.assertEqual(response.data['data']['email'], email)
			self.assertEqual(response.data['data']['role'], role)
			self.assertFalse(response.data['data']['account_exists'])

			wrong_role = self.client.get(reverse('accounts:public-invitation', kwargs={'role_slug': 'witness' if slug == 'lawyer' else 'lawyer', 'token': raw_token}))
			self.assertEqual(wrong_role.status_code, status.HTTP_400_BAD_REQUEST)
			invitation.refresh_from_db()
			self.assertEqual(invitation.status, Invitation.Status.PENDING)

	@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
	def test_lawyer_invitation_register_verify_accepts_once_through_role_endpoint(self):
		owner = self.active_user(email='lawyer-route-owner@example.test')
		will = Will.objects.create(owner=owner, title='Lawyer assignment will', content={})
		raw_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=owner, will=will, email='new-lawyer@example.test',
			role=Invitation.RoleChoices.LAWYER_VERIFIER, token_hash=Invitation.hash_token(raw_token),
		)
		url = reverse('accounts:public-invitation', kwargs={'role_slug': 'lawyer', 'token': raw_token})
		registration = self.client.post(url, {
			'email': invitation.email, 'first_name': 'New', 'last_name': 'Lawyer',
			'password': 'Lawyer-password-123!', 'password_confirmation': 'Lawyer-password-123!',
		}, format='json')
		self.assertEqual(registration.status_code, status.HTTP_201_CREATED, registration.data)
		lawyer = User.objects.get(email=invitation.email)
		self.assertEqual(lawyer.role, User.Role.LAWYER_VERIFIER)
		self.assertEqual(invitation.status, Invitation.Status.PENDING)
		lawyer.email_verified = True
		lawyer.account_status = User.AccountStatus.ACTIVE
		lawyer.save(update_fields=['email_verified', 'account_status', 'updated_at'])
		WalletIdentity.objects.create(
			user=lawyer,
			address=f'0x{lawyer.pk:040x}',
			wallet_type=WalletIdentity.WalletType.EOA,
			verified_at=timezone.now(),
		)
		self.client.force_authenticate(lawyer)
		accepted = self.client.post(url, {}, format='json')
		self.assertEqual(accepted.status_code, status.HTTP_200_OK, accepted.data)
		invitation.refresh_from_db()
		self.assertEqual(invitation.status, Invitation.Status.ACCEPTED)
		self.assertEqual(invitation.accepted_user, lawyer)
		self.assertIsNone(invitation.token_hash)
		reused = self.client.post(url, {}, format='json')
		self.assertEqual(reused.status_code, status.HTTP_400_BAD_REQUEST)

	@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
	def test_owner_resend_invalidates_old_collaborator_token_and_revoke_blocks_new_token(self):
		owner = self.active_user(email='resend-owner@example.test')
		will = Will.objects.create(owner=owner, title='Resend assignment will', content={})
		old_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=owner, will=will, email='resend-witness@example.test',
			role=Invitation.RoleChoices.WITNESS, token_hash=Invitation.hash_token(old_token),
		)
		self.client.force_authenticate(owner)
		resend = self.client.post(reverse('accounts:invitation-resend', kwargs={'pk': invitation.pk}), format='json')
		self.assertEqual(resend.status_code, status.HTTP_200_OK, resend.data)
		self.assertEqual(len(mail.outbox), 1)
		new_url = next(line for line in mail.outbox[0].body.splitlines() if '/invite/witness/' in line)
		new_token = new_url.rsplit('/', 1)[-1]
		old_url = reverse('accounts:public-invitation', kwargs={'role_slug': 'witness', 'token': old_token})
		self.assertEqual(self.client.get(old_url).status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(self.client.post(reverse('accounts:invitation-revoke', kwargs={'pk': invitation.pk}), format='json').status_code, status.HTTP_200_OK)
		new_url = reverse('accounts:public-invitation', kwargs={'role_slug': 'witness', 'token': new_token})
		self.assertEqual(self.client.get(new_url).status_code, status.HTTP_400_BAD_REQUEST)

	@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
	def test_invitation_recipient_can_resend_verification_without_consuming_invitation(self):
		owner = self.active_user()
		pending_user = User.objects.create_user(
			email='pending-witness@example.test',
			first_name='Pending',
			last_name='Witness',
			password='Strong-password-123!',
			role=User.Role.WITNESS,
			account_status=User.AccountStatus.PENDING_VERIFICATION,
			email_verified=False,
		)
		raw_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=owner,
			email=pending_user.email,
			role=Invitation.RoleChoices.WITNESS,
			token_hash=Invitation.hash_token(raw_token),
		)
		response = self.client.post(
			reverse('accounts:accept-invitation'),
			{'token': raw_token, 'action': 'RESEND_VERIFICATION'},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertTrue(response.data['verification_sent'])
		self.assertEqual(len(mail.outbox), 1)
		self.assertEqual(mail.outbox[0].to, [pending_user.email])
		self.assertIn('/verify-account?', mail.outbox[0].body)
		invitation.refresh_from_db()
		self.assertEqual(invitation.status, Invitation.Status.PENDING)
		self.assertEqual(invitation.token_hash, Invitation.hash_token(raw_token))
		self.assertIsNone(invitation.accepted_user)

	@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
	def test_verified_invited_lawyer_resend_does_not_claim_email_was_sent(self):
		owner = self.active_user(email='verified-witness-owner@example.test')
		verified_lawyer = self.active_user(
			email='verified-lawyer-witness@example.test',
			role=User.Role.LAWYER_VERIFIER,
		)
		raw_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=owner,
			email=verified_lawyer.email,
			role=Invitation.RoleChoices.LAWYER_VERIFIER,
			token_hash=Invitation.hash_token(raw_token),
		)

		response = self.client.post(
			reverse('accounts:accept-invitation'),
			{'token': raw_token, 'action': 'RESEND_VERIFICATION'},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertFalse(response.data['verification_sent'])
		self.assertIn('already verified', response.data['message'])
		self.assertEqual(len(mail.outbox), 0)
		invitation.refresh_from_db()
		self.assertEqual(invitation.role, Invitation.RoleChoices.LAWYER_VERIFIER)
		self.assertEqual(invitation.status, Invitation.Status.PENDING)
		self.assertEqual(invitation.token_hash, Invitation.hash_token(raw_token))

	def test_mismatched_global_role_can_sign_in_from_invitation_link_without_role_change(self):
		owner = self.active_user(email='invite-login-owner@example.test')
		lawyer = self.active_user(
			email='invite-login-lawyer@example.test',
			role=User.Role.LAWYER_VERIFIER,
		)
		raw_token = Invitation.generate_token()
		Invitation.objects.create(
			inviter=owner,
			email=lawyer.email,
			role=Invitation.RoleChoices.WITNESS,
			token_hash=Invitation.hash_token(raw_token),
		)

		response = self.client.post(
			reverse('accounts:login'),
			{
				'email': lawyer.email,
				'password': 'Strong-password-123!',
				'invitation_token': raw_token,
			},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertEqual(response.data['data']['user']['role'], User.Role.LAWYER_VERIFIER)
		invitation = Invitation.objects.get(email=lawyer.email)
		self.assertEqual(invitation.status, Invitation.Status.PENDING)

	def test_role_mismatched_invitation_can_resend_verification_for_existing_account(self):
		owner = self.active_user(email='mismatched-resend-owner@example.test')
		lawyer = self.active_user(
			email='mismatched-resend-lawyer@example.test',
			role=User.Role.LAWYER_VERIFIER,
		)
		raw_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=owner,
			email=lawyer.email,
			role=Invitation.RoleChoices.WITNESS,
			token_hash=Invitation.hash_token(raw_token),
		)

		response = self.client.post(
			reverse('accounts:accept-invitation'),
			{'token': raw_token, 'action': 'RESEND_VERIFICATION'},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertFalse(response.data['verification_sent'])
		self.assertIn('already verified', response.data['message'])
		self.assertEqual(len(mail.outbox), 0)
		invitation.refresh_from_db()
		self.assertEqual(invitation.status, Invitation.Status.PENDING)
		self.assertEqual(invitation.token_hash, Invitation.hash_token(raw_token))

	def test_testator_can_invite_lawyer_but_uses_dedicated_beneficiary_flow(self):
		testator = self.active_user()
		will = Will.objects.create(owner=testator, title='Legal Review Will', content={})
		login_response = self.client.post(
			reverse('accounts:login'),
			{'email': 'owner@example.com', 'password': 'Strong-password-123!'},
			format='json',
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")

		# Invite Lawyer
		resp1 = self.client.post(
			reverse('accounts:invitations'),
			{'email': 'lawyer@example.com', 'role': Invitation.RoleChoices.LAWYER_VERIFIER, 'will': will.pk},
			format='json',
		)
		self.assertEqual(resp1.status_code, status.HTTP_201_CREATED)

		# Invite Beneficiary
		resp2 = self.client.post(
			reverse('accounts:invitations'),
			{'email': 'beneficiary@example.com', 'role': Invitation.RoleChoices.BENEFICIARY},
			format='json',
		)
		self.assertEqual(resp2.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertFalse(Invitation.objects.filter(email='beneficiary@example.com').exists())

	def test_collaborator_lists_only_accepted_will_scoped_invitations(self):
		owner = self.active_user(email='collaboration-owner@example.com')
		other_owner = self.active_user(email='other-collaboration-owner@example.com')
		collaborator = self.active_user(email='collaborator@example.com', role=User.Role.LAWYER_VERIFIER)
		will = Will.objects.create(owner=owner, title='Scoped Will', content={})
		other_will = Will.objects.create(owner=other_owner, title='Other Will', content={})
		Invitation.objects.create(
			inviter=owner,
			accepted_user=collaborator,
			will=will,
			email=collaborator.email,
			role=Invitation.RoleChoices.LAWYER_VERIFIER,
			status=Invitation.Status.ACCEPTED,
			accepted_at=timezone.now(),
		)
		Invitation.objects.create(
			inviter=other_owner,
			accepted_user=collaborator,
			will=other_will,
			email=collaborator.email,
			role=Invitation.RoleChoices.WITNESS,
			status=Invitation.Status.ACCEPTED,
			accepted_at=timezone.now(),
		)
		self.client.force_authenticate(collaborator)

		response = self.client.get(reverse('accounts:my-collaborations'))

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		collaborations = {item['will']: item['role'] for item in response.data['data']}
		self.assertEqual(collaborations, {
			will.pk: Invitation.RoleChoices.LAWYER_VERIFIER,
			other_will.pk: Invitation.RoleChoices.WITNESS,
		})

	def test_invitee_must_verify_and_sign_in_before_accepting_invitation(self):
		testator = self.active_user()
		raw_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=testator,
			email='lawyer.sl@example.com',
			first_name='Alpha',
			last_name='Kargbo',
			role=Invitation.RoleChoices.LAWYER_VERIFIER,
			token_hash=Invitation.hash_token(raw_token),
		)

		# Query invitation details via GET
		get_resp = self.client.get(f"{reverse('accounts:accept-invitation')}?token={raw_token}")
		self.assertEqual(get_resp.status_code, status.HTTP_200_OK)
		self.assertEqual(get_resp.data['data']['role'], 'LAWYER_VERIFIER')
		self.assertEqual(get_resp.data['data']['email'], 'lawyer.sl@example.com')
		self.assertNotIn('token', get_resp.data['data'])

		registration_response = self.client.post(
			reverse('accounts:accept-invitation'),
			{
				'token': raw_token,
				'email': 'lawyer.sl@example.com',
				'first_name': 'Alpha',
				'last_name': 'Kargbo',
				'phone_number': '+23276000111',
				'password': 'Lawyer-password-123!',
				'password_confirmation': 'Lawyer-password-123!',
			},
			format='json',
		)
		self.assertEqual(registration_response.status_code, status.HTTP_201_CREATED)
		self.assertNotIn('access', registration_response.data['data'])
		self.assertEqual(registration_response.data['data']['account_status'], User.AccountStatus.PENDING_VERIFICATION)

		# Verify created user
		new_user = User.objects.get(email='lawyer.sl@example.com')
		self.assertEqual(new_user.role, User.Role.LAWYER_VERIFIER)
		self.assertEqual(new_user.account_status, User.AccountStatus.PENDING_VERIFICATION)
		self.assertFalse(new_user.email_verified)
		self.assertIsNone(invitation.accepted_user)
		self.assertEqual(invitation.status, Invitation.Status.PENDING)

		uid = urlsafe_base64_encode(force_bytes(new_user.pk))
		verify_response = self.client.post(
			reverse('accounts:verify-email'),
			{'uid': uid, 'token': default_token_generator.make_token(new_user)},
			format='json',
		)
		self.assertEqual(verify_response.status_code, status.HTTP_200_OK)
		login_response = self.client.post(
			reverse('accounts:login'),
			{
				'email': new_user.email,
				'password': 'Lawyer-password-123!',
				'invitation_token': raw_token,
			},
			format='json',
		)
		self.assertEqual(login_response.status_code, status.HTTP_200_OK)
		WalletIdentity.objects.create(
			user=new_user,
			address=f'0x{new_user.pk:040x}',
			wallet_type=WalletIdentity.WalletType.EOA,
			verified_at=timezone.now(),
		)
		self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login_response.data['data']['access']}")
		accept_response = self.client.post(
			reverse('accounts:accept-invitation'),
			{'token': raw_token},
			format='json',
		)
		self.assertEqual(accept_response.status_code, status.HTTP_200_OK)

		# Verify invitation status updated
		invitation.refresh_from_db()
		self.assertEqual(invitation.status, Invitation.Status.ACCEPTED)
		self.assertIsNotNone(invitation.accepted_at)
		self.assertEqual(invitation.accepted_user, new_user)
		self.assertIsNone(invitation.token_hash)
		self.assertTrue(AuditEvent.objects.filter(event_type=AuditEvent.EventType.INVITATION_ACCEPTED).exists())

	def test_existing_matching_account_acceptance_preserves_global_role(self):
		owner = self.active_user(
			email='existing-invitee@example.com',
			role=User.Role.LAWYER_VERIFIER,
		)
		raw_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=self.active_user(email='owner-inviter@example.com'),
			email=owner.email,
			role=Invitation.RoleChoices.LAWYER_VERIFIER,
			token_hash=Invitation.hash_token(raw_token),
		)
		from rest_framework_simplejwt.tokens import RefreshToken
		self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(owner).access_token}')

		response = self.client.post(
			reverse('accounts:accept-invitation'),
			{'token': raw_token},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		owner.refresh_from_db()
		invitation.refresh_from_db()
		self.assertEqual(owner.role, User.Role.LAWYER_VERIFIER)
		self.assertEqual(invitation.accepted_user, owner)

	def test_existing_owner_can_accept_witness_invitation_and_use_scoped_collaboration(self):
		owner = self.active_user(email='witness-scope-owner@example.com')
		invitee = self.active_user(email='owner-as-witness@example.com', role=User.Role.OWNER)
		will = Will.objects.create(owner=owner, title='Witness Role Scope Will', content={})
		raw_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=owner,
			will=will,
			email=invitee.email,
			role=Invitation.RoleChoices.WITNESS,
			token_hash=Invitation.hash_token(raw_token),
		)
		from rest_framework_simplejwt.tokens import RefreshToken
		self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(invitee).access_token}')

		response = self.client.post(
			reverse('accounts:accept-invitation'),
			{'token': raw_token},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		invitee.refresh_from_db()
		invitation.refresh_from_db()
		self.assertEqual(invitee.role, User.Role.OWNER)
		self.assertEqual(invitation.role, Invitation.RoleChoices.WITNESS)
		self.assertEqual(invitation.status, Invitation.Status.ACCEPTED)
		self.assertEqual(invitation.accepted_user, invitee)
		self.assertIsNone(invitation.token_hash)
		collaborations = self.client.get(reverse('accounts:my-collaborations'))
		self.assertEqual(collaborations.status_code, status.HTTP_200_OK)
		self.assertEqual(collaborations.data['data'][0]['role'], Invitation.RoleChoices.WITNESS)
		self.assertEqual(collaborations.data['data'][0]['will'], will.pk)

	def test_owner_can_invite_existing_account_for_will_scoped_role(self):
		owner = self.active_user(email='role-mismatch-owner@example.com')
		lawyer = self.active_user(
			email='existing-lawyer-invitee@example.com',
			role=User.Role.LAWYER_VERIFIER,
		)
		will = Will.objects.create(owner=owner, title='Role Match Will', content={})
		self.client.force_authenticate(owner)

		response = self.client.post(
			reverse('accounts:invitations'),
			{'email': lawyer.email, 'role': Invitation.RoleChoices.WITNESS, 'will': will.pk},
			format='json',
		)

		self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
		self.assertEqual(response.data['data']['role'], Invitation.RoleChoices.WITNESS)
		lawyer.refresh_from_db()
		self.assertEqual(lawyer.role, User.Role.LAWYER_VERIFIER)
		self.assertTrue(Invitation.objects.filter(will=will, email__iexact=lawyer.email).exists())

	def test_invitation_list_includes_minimal_profile_for_accepted_collaborator(self):
		owner = self.active_user(email='profile-owner@example.com')
		collaborator = self.active_user(
			email='profile-witness@example.com',
			first_name='Jane',
			last_name='Witness',
			avatar='avatars/jane.jpg',
			role=User.Role.WITNESS,
		)
		Invitation.objects.create(
			inviter=owner,
			accepted_user=collaborator,
			email=collaborator.email,
			first_name='Invited',
			role=Invitation.RoleChoices.WITNESS,
			status=Invitation.Status.ACCEPTED,
			accepted_at=timezone.now(),
		)
		from rest_framework_simplejwt.tokens import RefreshToken
		self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(owner).access_token}')

		response = self.client.get(reverse('accounts:invitations'))

		self.assertEqual(response.status_code, status.HTTP_200_OK)
		self.assertEqual(response.data['data'][0]['accepted_user_profile'], {
			'first_name': 'Jane',
			'last_name': 'Witness',
			'avatar': 'http://testserver/media/avatars/jane.jpg',
		})

	# --- 10. OBJECT PERMISSIONS AND IS_OWNER TESTS ---

	def test_is_owner_permission_allows_owner_and_rejects_others(self):
		owner = self.active_user(email='owner1@example.com')
		other_user = self.active_user(email='other@example.com')

		class MockResource:
			def __init__(self, owner):
				self.owner = owner

		resource = MockResource(owner=owner)
		permission = IsOwner()

		class MockRequest:
			def __init__(self, user):
				self.user = user

		self.assertTrue(permission.has_object_permission(MockRequest(owner), None, resource))
		self.assertFalse(permission.has_object_permission(MockRequest(other_user), None, resource))


class WalletIdentityApiTests(APITestCase):
	def active_user(self, **overrides):
		values = {
			'email': 'wallet-owner@example.test',
			'first_name': 'Wallet',
			'last_name': 'Owner',
			'password': 'Strong-password-123!',
			'account_status': User.AccountStatus.ACTIVE,
			'email_verified': True,
			'role': User.Role.OWNER,
		}
		values.update(overrides)
		password = values.pop('password')
		return User.objects.create_user(password=password, **values)

	def test_eoa_wallet_challenge_link_verify_and_replay(self):
		user = self.active_user()
		private_key = '0x' + '11' * 32
		account = Account.from_key(private_key)
		address = account.address
		self.client.force_authenticate(user)

		challenge_response = self.client.post(
			reverse('accounts:wallet-challenge'),
			{'address': address, 'purpose': 'LINK'},
			format='json',
		)
		self.assertEqual(challenge_response.status_code, status.HTTP_201_CREATED)
		challenge = challenge_response.data['data']
		signature = Account.sign_message(
			encode_defunct(text=challenge['message']),
			private_key=private_key,
		).signature.hex()

		with patch('apps.accounts.services.Web3') as mock_web3:
			mock_web3.HTTPProvider = RealWeb3.HTTPProvider
			mock_web3.to_checksum_address = RealWeb3.to_checksum_address
			mock_web3.to_bytes = RealWeb3.to_bytes
			mock_web3.return_value.eth.chain_id = 31337
			mock_web3.return_value.eth.get_code.return_value = b''
			verify_response = self.client.post(
				reverse('accounts:wallet-verify'),
				{'challenge_id': challenge['challenge_id'], 'address': address, 'signature': signature},
				format='json',
			)
		self.assertEqual(verify_response.status_code, status.HTTP_200_OK)
		self.assertTrue(WalletIdentity.objects.filter(user=user, is_active=True, address=address.lower()).exists())
		with patch('apps.accounts.services.Web3') as mock_web3:
			mock_web3.HTTPProvider = RealWeb3.HTTPProvider
			mock_web3.to_checksum_address = RealWeb3.to_checksum_address
			mock_web3.to_bytes = RealWeb3.to_bytes
			mock_web3.return_value.eth.chain_id = 31337
			mock_web3.return_value.eth.get_code.return_value = b''
			replay_response = self.client.post(
				reverse('accounts:wallet-verify'),
				{'challenge_id': challenge['challenge_id'], 'address': address, 'signature': signature},
				format='json',
			)
		self.assertEqual(replay_response.status_code, status.HTTP_409_CONFLICT)

		response = self.client.post(
			reverse('accounts:wallet-challenge'),
			{'address': '0x' + '22' * 20, 'purpose': 'LINK'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

	def test_wallet_challenge_expiry_and_address_mismatch_fail(self):
		user = self.active_user(email='mismatch-wallet@example.test')
		address = '0x' + '33' * 20
		self.client.force_authenticate(user)
		response = self.client.post(
			reverse('accounts:wallet-challenge'),
			{'address': address},
			format='json',
		)
		challenge = response.data['data']
		verify = self.client.post(
			reverse('accounts:wallet-verify'),
			{'challenge_id': challenge['challenge_id'], 'address': '0x' + '44' * 20, 'signature': '0x1234'},
			format='json',
		)
		self.assertEqual(verify.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(verify.data['error']['code'], 'CHALLENGE_ADDRESS_MISMATCH')
		wallet_challenge = WalletChallenge.objects.get(pk=challenge['challenge_id'])
		wallet_challenge.expires_at = timezone.now() - timedelta(seconds=1)
		wallet_challenge.save(update_fields=['expires_at'])
		expired = self.client.post(
			reverse('accounts:wallet-verify'),
			{'challenge_id': challenge['challenge_id'], 'address': address, 'signature': '0x1234'},
			format='json',
		)
		self.assertEqual(expired.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(expired.data['error']['code'], 'CHALLENGE_EXPIRED')
		self.assertTrue(AuditEvent.objects.filter(
			event_type=AuditEvent.EventType.SECURITY_ALERT,
			details__reason='expired',
		).exists())

	def test_eoa_verification_recovers_actual_signer_and_rejects_substitution(self):
		account = Account.from_key('0x' + '12' * 32)
		other_account = Account.from_key('0x' + '34' * 32)
		message = 'WillChain EOA verification test'
		signature = Account.sign_message(encode_defunct(text=message), private_key='0x' + '12' * 32).signature.hex()
		with patch('apps.accounts.services.Web3') as mock_web3:
			mock_web3.HTTPProvider = RealWeb3.HTTPProvider
			mock_web3.to_checksum_address = RealWeb3.to_checksum_address
			mock_web3.to_bytes = RealWeb3.to_bytes
			mock_web3.return_value.eth.chain_id = 31337
			mock_web3.return_value.eth.get_code.return_value = b''
			self.assertEqual(
				verify_wallet_signature(account.address, 31337, message, signature),
				('EOA', account.address.lower()),
			)
			with self.assertRaisesRegex(ValueError, 'not signed by the submitted address'):
				verify_wallet_signature(other_account.address, 31337, message, signature)

	def test_erc1271_uses_eip191_digest_and_checks_magic_value(self):
		address = '0x' + 'ab' * 20
		message = 'WillChain ERC-1271 verification test'
		signature = '0x' + 'cd' * 65
		with patch('apps.accounts.services.Web3') as mock_web3:
			mock_web3.HTTPProvider = RealWeb3.HTTPProvider
			mock_web3.to_checksum_address = RealWeb3.to_checksum_address
			mock_web3.to_bytes = RealWeb3.to_bytes
			rpc = mock_web3.return_value
			rpc.eth.chain_id = 31337
			rpc.eth.get_code.return_value = b'\x60\x00'
			contract = rpc.eth.contract.return_value
			contract.functions.isValidSignature.return_value.call.return_value = bytes.fromhex('1626ba7e')

			self.assertEqual(
				verify_wallet_signature(address, 31337, message, signature),
				('ERC1271', address.lower()),
			)
			call_args = contract.functions.isValidSignature.call_args.args
			self.assertEqual(call_args[0], defunct_hash_message(text=message))
			self.assertEqual(len(call_args[0]), 32)
			self.assertEqual(call_args[1], bytes.fromhex('cd' * 65))

			contract.functions.isValidSignature.return_value.call.return_value = bytes.fromhex('00000000')
			with self.assertRaisesRegex(ValueError, 'Invalid ERC-1271'):
				verify_wallet_signature(address, 31337, message, signature)
			rpc.eth.get_code.return_value = b'\x00'
			contract.functions.isValidSignature.reset_mock()
			with self.assertRaisesRegex(ValueError, 'Invalid ERC-1271'):
				verify_wallet_signature(address, 31337, message, signature)
			contract.functions.isValidSignature.assert_called_once()

	def test_erc1271_rpc_errors_and_chain_mismatch_fail_closed(self):
		address = '0x' + 'ef' * 20
		with patch('apps.accounts.services.Web3') as mock_web3:
			mock_web3.HTTPProvider = RealWeb3.HTTPProvider
			mock_web3.to_checksum_address = RealWeb3.to_checksum_address
			mock_web3.to_bytes = RealWeb3.to_bytes
			rpc = mock_web3.return_value
			rpc.eth.chain_id = 1
			with self.assertRaisesRegex(ValueError, 'chain verification is unavailable'):
				verify_wallet_signature(address, 31337, 'message', '0x' + '01' * 65)
			rpc.eth.chain_id = 31337
			rpc.eth.get_code.side_effect = RuntimeError('RPC unavailable')
			with self.assertRaisesRegex(ValueError, 'chain verification is unavailable'):
				verify_wallet_signature(address, 31337, 'message', '0x' + '01' * 65)

	def test_recovery_request_has_72_hour_hold_and_duplicate_is_blocked(self):
		user = self.active_user(email='recovery-wallet@example.test')
		self.client.force_authenticate(user)
		response = self.client.post(
			reverse('accounts:wallet-recovery-request'),
			{'requested_address': '0x' + '55' * 20, 'reason': 'Lost access to my wallet'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_201_CREATED)
		requested = WalletRecoveryRequest.objects.get(pk=response.data['data']['id'])
		self.assertGreaterEqual(
			(requested.eligible_at - requested.requested_at).total_seconds(),
			72 * 60 * 60,
		)
		duplicate = self.client.post(
			reverse('accounts:wallet-recovery-request'),
			{'requested_address': '0x' + '66' * 20},
			format='json',
		)
		self.assertEqual(duplicate.status_code, status.HTTP_409_CONFLICT)

	def test_admin_cannot_approve_recovery_before_hold(self):
		user = self.active_user(email='recovering@example.test')
		admin = self.active_user(email='wallet-admin@example.test', role=User.Role.ADMINISTRATOR)
		recovery = WalletRecoveryRequest.objects.create(
			user=user,
			requested_address='0x' + '77' * 20,
			eligible_at=timezone.now() + timedelta(hours=72),
		)
		self.client.force_authenticate(admin)
		response = self.client.post(
			reverse('accounts:wallet-recovery-review', kwargs={'pk': recovery.pk}),
			{'action': 'APPROVED', 'review_notes': 'Identity review complete'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
		recovery.refresh_from_db()
		self.assertEqual(recovery.status, WalletRecoveryRequest.Status.PENDING)

	def test_recovery_review_is_transactional_and_requires_another_administrator(self):
		user = self.active_user(email='recovery-review-user@example.test')
		admin = self.active_user(email='recovery-review-admin@example.test', role=User.Role.ADMINISTRATOR)
		recovery = WalletRecoveryRequest.objects.create(
			user=user,
			requested_address='0x' + '88' * 20,
			eligible_at=timezone.now() - timedelta(seconds=1),
		)
		self.client.force_authenticate(admin)
		response = self.client.post(
			reverse('accounts:wallet-recovery-review', kwargs={'pk': recovery.pk}),
			{'action': 'APPROVED', 'review_notes': 'Independent review complete'},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
		recovery.refresh_from_db()
		self.assertEqual(recovery.status, WalletRecoveryRequest.Status.APPROVED)
		self.assertEqual(recovery.reviewed_by, admin)

	def test_administrator_cannot_review_own_recovery_or_request_wallet_recovery(self):
		admin = self.active_user(email='self-review-admin@example.test', role=User.Role.ADMINISTRATOR)
		recovery = WalletRecoveryRequest.objects.create(
			user=admin,
			requested_address='0x' + '99' * 20,
			eligible_at=timezone.now() - timedelta(seconds=1),
		)
		self.client.force_authenticate(admin)
		review = self.client.post(
			reverse('accounts:wallet-recovery-review', kwargs={'pk': recovery.pk}),
			{'action': 'APPROVED'},
			format='json',
		)
		self.assertEqual(review.status_code, status.HTTP_403_FORBIDDEN)
		self.assertEqual(review.data['error']['code'], 'SELF_REVIEW_FORBIDDEN')
		request = self.client.post(
			reverse('accounts:wallet-recovery-request'),
			{'requested_address': '0x' + 'aa' * 20},
			format='json',
		)
		self.assertEqual(request.status_code, status.HTTP_400_BAD_REQUEST)
		self.assertEqual(request.data['error']['code'], 'WALLET_NOT_REQUIRED')

	def test_concurrent_recovery_uniqueness_is_backed_by_database_constraint(self):
		user = self.active_user(email='unique-recovery@example.test')
		WalletRecoveryRequest.objects.create(
			user=user,
			requested_address='0x' + 'ab' * 20,
			eligible_at=timezone.now() + timedelta(hours=72),
		)
		with self.assertRaises(IntegrityError):
			with transaction.atomic():
				WalletRecoveryRequest.objects.create(
					user=user,
					requested_address='0x' + 'ac' * 20,
					eligible_at=timezone.now() + timedelta(hours=72),
				)

	def test_unlinked_user_cannot_accept_authenticated_invitation(self):
		owner = self.active_user(email='unlinked-inviter@example.test')
		invitee = self.active_user(email='unlinked-invitee@example.test', role=User.Role.WITNESS)
		raw_token = Invitation.generate_token()
		invitation = Invitation.objects.create(
			inviter=owner,
			email=invitee.email,
			role=Invitation.RoleChoices.WITNESS,
			token_hash=Invitation.hash_token(raw_token),
		)
		self.client.force_authenticate(invitee)
		response = self.client.post(
			reverse('accounts:accept-invitation'),
			{'token': raw_token},
			format='json',
		)
		self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
		invitation.refresh_from_db()
		self.assertEqual(invitation.status, Invitation.Status.PENDING)


@skipUnless(connection.vendor == 'postgresql', 'Requires an explicitly configured PostgreSQL test database.')
class PostgresWalletRecoveryIntegrationTests(APITransactionTestCase):
	reset_sequences = True

	def create_user(self, email, role=User.Role.OWNER):
		return User.objects.create_user(
			email=email,
			first_name='Wallet',
			last_name='Recovery',
			password='Strong-password-123!',
			account_status=User.AccountStatus.ACTIVE,
			email_verified=True,
			role=role,
		)

	def test_concurrent_recovery_submissions_allow_only_one_active_request(self):
		user = self.create_user('postgres-concurrent-recovery@example.test')
		start = Barrier(2)

		def submit_recovery(address):
			close_old_connections()
			try:
				client = APIClient()
				client.force_authenticate(user=user)
				start.wait(timeout=10)
				response = client.post(
					reverse('accounts:wallet-recovery-request'),
					{'requested_address': address, 'reason': 'Concurrent request test'},
					format='json',
				)
				return response.status_code
			finally:
				close_old_connections()

		addresses = ('0x' + 'a1' * 20, '0x' + 'a2' * 20)
		with ThreadPoolExecutor(max_workers=2) as executor:
			statuses = list(executor.map(submit_recovery, addresses))

		self.assertCountEqual(statuses, [status.HTTP_201_CREATED, status.HTTP_409_CONFLICT])
		self.assertEqual(
			WalletRecoveryRequest.objects.filter(
				user=user,
				status__in=(WalletRecoveryRequest.Status.PENDING, WalletRecoveryRequest.Status.APPROVED),
			).count(),
			1,
		)

	def test_replacement_requires_a_valid_signature_and_atomically_switches_wallet(self):
		user = self.create_user('postgres-replacement@example.test')
		admin = self.create_user('postgres-recovery-admin@example.test', User.Role.ADMINISTRATOR)
		old_wallet = WalletIdentity.objects.create(
			user=user,
			address='0x' + 'b1' * 20,
			wallet_type=WalletIdentity.WalletType.EOA,
			verified_at=timezone.now(),
		)
		private_key = '0x' + '31' * 32
		new_address = Account.from_key(private_key).address.lower()
		recovery = WalletRecoveryRequest.objects.create(
			user=user,
			requested_address=new_address,
			status=WalletRecoveryRequest.Status.APPROVED,
			eligible_at=timezone.now() - timedelta(seconds=1),
			reviewed_by=admin,
			reviewed_at=timezone.now(),
		)
		client = APIClient()
		client.force_authenticate(user=user)
		challenge_response = client.post(
			reverse('accounts:wallet-challenge'),
			{'address': new_address, 'purpose': 'REPLACE'},
			format='json',
		)
		self.assertEqual(challenge_response.status_code, status.HTTP_201_CREATED, challenge_response.data)
		challenge = challenge_response.data['data']
		valid_signature = Account.sign_message(
			encode_defunct(text=challenge['message']),
			private_key=private_key,
		).signature.hex()
		invalid_signature = Account.sign_message(
			encode_defunct(text=challenge['message']),
			private_key='0x' + '32' * 32,
		).signature.hex()

		with patch('apps.accounts.services.Web3') as mock_web3:
			mock_web3.HTTPProvider = RealWeb3.HTTPProvider
			mock_web3.to_checksum_address = RealWeb3.to_checksum_address
			mock_web3.to_bytes = RealWeb3.to_bytes
			mock_web3.return_value.eth.chain_id = 31337
			mock_web3.return_value.eth.get_code.return_value = b''

			rejected = client.post(
				reverse('accounts:wallet-verify'),
				{
					'challenge_id': challenge['challenge_id'],
					'address': new_address,
					'signature': invalid_signature,
				},
				format='json',
			)
			self.assertEqual(rejected.status_code, status.HTTP_400_BAD_REQUEST)
			old_wallet.refresh_from_db()
			self.assertTrue(old_wallet.is_active)
			self.assertFalse(WalletIdentity.objects.filter(user=user, address=new_address).exists())
			self.assertIsNone(WalletChallenge.objects.get(pk=challenge['challenge_id']).consumed_at)

			from apps.workflow.blockchain import WorkflowUnavailable

			with patch(
				'apps.workflow.blockchain.revoke_signer',
				side_effect=WorkflowUnavailable('RPC unavailable'),
			):
				blocked = client.post(
					reverse('accounts:wallet-verify'),
					{
						'challenge_id': challenge['challenge_id'],
						'address': new_address,
						'signature': valid_signature,
					},
					format='json',
				)
			self.assertEqual(blocked.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
			old_wallet.refresh_from_db()
			self.assertTrue(old_wallet.is_active)
			self.assertFalse(WalletIdentity.objects.filter(user=user, address=new_address).exists())
			self.assertIsNone(WalletChallenge.objects.get(pk=challenge['challenge_id']).consumed_at)

			with patch('apps.workflow.blockchain.revoke_signer') as revoke_signer:
				verified = client.post(
					reverse('accounts:wallet-verify'),
					{
						'challenge_id': challenge['challenge_id'],
						'address': new_address,
						'signature': valid_signature,
					},
					format='json',
				)
				revoke_signer.assert_called_once_with(old_wallet.address)

		self.assertEqual(verified.status_code, status.HTTP_200_OK, verified.data)
		old_wallet.refresh_from_db()
		recovery.refresh_from_db()
		challenge_record = WalletChallenge.objects.get(pk=challenge['challenge_id'])
		new_wallet = WalletIdentity.objects.get(user=user, address=new_address, is_active=True)
		self.assertFalse(old_wallet.is_active)
		self.assertIsNotNone(old_wallet.revoked_at)
		self.assertEqual(new_wallet.wallet_type, WalletIdentity.WalletType.EOA)
		self.assertEqual(recovery.status, WalletRecoveryRequest.Status.COMPLETED)
		self.assertIsNotNone(recovery.completed_at)
		self.assertIsNotNone(challenge_record.consumed_at)
		self.assertTrue(AuditEvent.objects.filter(
			event_type=AuditEvent.EventType.WALLET_REPLACEMENT_STARTED,
			actor=user,
			target_user=user,
		).exists())
