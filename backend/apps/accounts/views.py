import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from django.db import IntegrityError, transaction
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from rest_framework import generics, permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken

from apps.audit.models import AuditEvent
from .models import Invitation, User, WalletChallenge, WalletIdentity, WalletRecoveryRequest
from .permissions import IsActiveAccount, IsAdministrator, IsOwner, IsTestator
from .serializers import (
	ChangePasswordSerializer,
	ForgotPasswordSerializer,
	GoogleIdTokenSerializer,
	InvitationSerializer,
	LoginSerializer,
	RegistrationSerializer,
	ResetPasswordSerializer,
	UserSerializer,
	VerifyEmailSerializer,
	WalletChallengeSerializer,
	WalletRecoveryRequestSerializer,
	WalletRecoveryReviewSerializer,
	WalletVerifySerializer,
)
from .services import (
	change_password,
	log_audit_event,
	send_email_verification,
	send_invitation_email,
	send_password_reset,
	verify_google_id_token,
	normalize_evm_address,
	verify_wallet_signature,
)

REFRESH_COOKIE_NAME = 'willchain_refresh'
REFRESH_COOKIE_MAX_AGE = 7 * 24 * 60 * 60
PUBLIC_INVITATION_ROLES = {
	'lawyer': Invitation.RoleChoices.LAWYER_VERIFIER,
	'witness': Invitation.RoleChoices.WITNESS,
}


def set_refresh_cookie(response, refresh_token):
	response.set_cookie(
		REFRESH_COOKIE_NAME,
		str(refresh_token),
		max_age=REFRESH_COOKIE_MAX_AGE,
		httponly=True,
		secure=settings.AUTH_REFRESH_COOKIE_SECURE,
		samesite='Lax',
		path='/api/v1/auth/',
	)


class RegisterView(generics.CreateAPIView):
	serializer_class = RegistrationSerializer
	permission_classes = (permissions.AllowAny,)
	throttle_scope = 'auth'

	def create(self, request, *args, **kwargs):
		serializer = self.get_serializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		user = serializer.save()
		send_email_verification(user)
		log_audit_event(
			AuditEvent.EventType.USER_REGISTERED,
			request=request,
			target_user=user,
			details={'email': user.email, 'role': user.role},
		)
		return Response(
			{
				'data': UserSerializer(user).data,
				'message': 'Account created. Complete email verification before logging in.',
			},
			status=status.HTTP_201_CREATED,
		)


class LoginView(APIView):
	permission_classes = (permissions.AllowAny,)
	throttle_scope = 'auth'

	def post(self, request):
		serializer = LoginSerializer(data=request.data)
		if not serializer.is_valid():
			log_audit_event(
				AuditEvent.EventType.LOGIN_FAILED,
				request=request,
				details={'attempted_email': request.data.get('email', '')},
			)
			serializer.is_valid(raise_exception=True)

		user = serializer.validated_data['user']
		refresh = RefreshToken.for_user(user)
		response = Response({'data': {'access': str(refresh.access_token), 'user': UserSerializer(user).data}})
		set_refresh_cookie(response, refresh)
		response.set_cookie('csrftoken', get_token(request), samesite='Lax')

		log_audit_event(
			AuditEvent.EventType.LOGIN_SUCCESS,
			request=request,
			actor=user,
			details={'email': user.email, 'role': user.role},
		)
		return response


def issue_jwt_response(user, request):
	refresh = RefreshToken.for_user(user)
	response = Response({'data': {'access': str(refresh.access_token), 'user': UserSerializer(user).data}})
	set_refresh_cookie(response, refresh)
	response.set_cookie('csrftoken', get_token(request), samesite='Lax')
	return response


class RefreshView(APIView):
	permission_classes = (permissions.AllowAny,)

	def post(self, request):
		raw_refresh = request.COOKIES.get(REFRESH_COOKIE_NAME)
		if not raw_refresh:
			return Response(
				{'error': {'code': 'AUTHENTICATION_REQUIRED', 'message': 'Refresh token is required.'}},
				status=status.HTTP_401_UNAUTHORIZED,
			)
		try:
			old_refresh = RefreshToken(raw_refresh)
			user = User.objects.get(pk=old_refresh['user_id'])
		except (TokenError, User.DoesNotExist, KeyError):
			return Response(
				{'error': {'code': 'INVALID_TOKEN', 'message': 'Refresh token is invalid.'}},
				status=status.HTTP_401_UNAUTHORIZED,
			)
		if user.account_status != User.AccountStatus.ACTIVE or not user.email_verified:
			return Response(
				{'error': {'code': 'ACCOUNT_INACTIVE', 'message': 'Account is not active.'}},
				status=status.HTTP_401_UNAUTHORIZED,
			)
		old_refresh.blacklist()
		new_refresh = RefreshToken.for_user(user)
		response = Response({'data': {'access': str(new_refresh.access_token)}})
		set_refresh_cookie(response, new_refresh)
		return response


class LogoutView(APIView):
	permission_classes = (IsActiveAccount,)
	wallet_onboarding_exempt = True

	def post(self, request):
		raw_refresh = request.COOKIES.get(REFRESH_COOKIE_NAME)
		if raw_refresh:
			try:
				RefreshToken(raw_refresh).blacklist()
			except TokenError:
				pass
		log_audit_event(
			AuditEvent.EventType.LOGOUT,
			request=request,
			actor=request.user,
		)
		response = Response(status=status.HTTP_204_NO_CONTENT)
		response.delete_cookie(REFRESH_COOKIE_NAME, path='/api/v1/auth/')
		return response


class MeView(generics.RetrieveUpdateAPIView):
	serializer_class = UserSerializer
	permission_classes = (IsActiveAccount, IsOwner)
	wallet_onboarding_exempt = True

	def get_object(self):
		obj = self.request.user
		self.check_object_permissions(self.request, obj)
		return obj

	def retrieve(self, request, *args, **kwargs):
		instance = self.get_object()
		serializer = self.get_serializer(instance)
		return Response({'data': serializer.data})

	def update(self, request, *args, **kwargs):
		partial = kwargs.pop('partial', False)
		instance = self.get_object()
		serializer = self.get_serializer(instance, data=request.data, partial=partial)
		serializer.is_valid(raise_exception=True)
		self.perform_update(serializer)
		return Response({'data': serializer.data, 'message': 'Profile updated successfully.'})


class ChangePasswordView(APIView):
	permission_classes = (IsActiveAccount,)
	wallet_onboarding_exempt = True

	def post(self, request):
		serializer = ChangePasswordSerializer(data=request.data, context={'request': request})
		serializer.is_valid(raise_exception=True)
		change_password(request.user, serializer.validated_data['new_password'])
		log_audit_event(
			AuditEvent.EventType.PASSWORD_CHANGED,
			request=request,
			actor=request.user,
		)
		return Response({'data': None, 'message': 'Password changed successfully.'})


class ForgotPasswordView(APIView):
	permission_classes = (permissions.AllowAny,)
	throttle_scope = 'auth'

	def post(self, request):
		serializer = ForgotPasswordSerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		user = User.objects.filter(
			email__iexact=serializer.validated_data['email'],
			account_status=User.AccountStatus.ACTIVE,
		).first()
		if user:
			send_password_reset(user)
			log_audit_event(
				AuditEvent.EventType.PASSWORD_RESET_REQUESTED,
				request=request,
				target_user=user,
				details={'email': user.email},
			)
		return Response({'data': None, 'message': 'If the account exists, reset instructions will be sent.'})


class ResetPasswordView(APIView):
	permission_classes = (permissions.AllowAny,)
	throttle_scope = 'auth'

	def post(self, request):
		serializer = ResetPasswordSerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		user = serializer.validated_data['user']
		change_password(user, serializer.validated_data['new_password'])
		log_audit_event(
			AuditEvent.EventType.PASSWORD_RESET_COMPLETED,
			request=request,
			target_user=user,
			details={'email': user.email},
		)
		return Response({'data': None, 'message': 'Password reset successfully.'})


class VerifyEmailView(APIView):
	permission_classes = (permissions.AllowAny,)

	def post(self, request):
		serializer = VerifyEmailSerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		try:
			user_id = force_str(urlsafe_base64_decode(serializer.validated_data['uid']))
			user = User.objects.get(pk=user_id)
		except (User.DoesNotExist, ValueError, TypeError):
			return Response(
				{'error': {'code': 'INVALID_VERIFICATION', 'message': 'Verification request is invalid.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		if user.email_verified:
			return Response(
				{'error': {'code': 'ALREADY_VERIFIED', 'message': 'Email address is already verified. Please sign in.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		if user.account_status != User.AccountStatus.PENDING_VERIFICATION:
			return Response(
				{'error': {'code': 'INVALID_STATUS', 'message': 'This account cannot be activated via email verification.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		if not default_token_generator.check_token(user, serializer.validated_data['token']):
			return Response(
				{'error': {'code': 'INVALID_VERIFICATION', 'message': 'Verification link is invalid or has expired.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		user.email_verified = True
		user.account_status = User.AccountStatus.ACTIVE
		user.save(update_fields=['email_verified', 'account_status', 'updated_at'])

		log_audit_event(
			AuditEvent.EventType.EMAIL_VERIFIED,
			request=request,
			target_user=user,
			details={'email': user.email},
		)
		return Response({'data': UserSerializer(user).data, 'message': 'Email verified successfully.'})


class InvitationListView(generics.ListCreateAPIView):
	serializer_class = InvitationSerializer
	permission_classes = (IsActiveAccount, IsTestator)

	def get_queryset(self):
		return Invitation.objects.filter(inviter=self.request.user).select_related('accepted_user', 'will')

	def list(self, request, *args, **kwargs):
		queryset = self.get_queryset()
		serializer = self.get_serializer(queryset, many=True)
		return Response({'data': serializer.data})

	@transaction.atomic
	def create(self, request, *args, **kwargs):
		serializer = self.get_serializer(data=request.data, context={'request': request})
		serializer.is_valid(raise_exception=True)
		invitation = serializer.save()
		AuditEvent.objects.create(
			event_type=AuditEvent.EventType.INVITATION_SENT,
			actor=request.user,
			details={'invitation_id': invitation.pk, 'role': invitation.role},
		)
		send_invitation_email(invitation, serializer.context['raw_invitation_token'])
		return Response(
			{
				'data': serializer.data,
				'message': f'Invitation sent to {invitation.email} as {invitation.get_role_display()}.',
			},
			status=status.HTTP_201_CREATED,
		)


class InvitationResendView(APIView):
	"""Owner-only resend that atomically replaces a pending invitation token."""
	permission_classes = (IsActiveAccount, IsTestator)
	throttle_scope = 'auth'

	@transaction.atomic
	def post(self, request, pk):
		invitation = Invitation.objects.select_for_update().filter(
			pk=pk,
			inviter=request.user,
			role__in=(Invitation.RoleChoices.WITNESS, Invitation.RoleChoices.LAWYER_VERIFIER),
		).first()
		if not invitation:
			return Response({'error': {'code': 'INVITATION_NOT_FOUND', 'message': 'Invitation not found.'}}, status=status.HTTP_404_NOT_FOUND)
		if invitation.status != Invitation.Status.PENDING:
			return Response({'error': {'code': 'INVITATION_NOT_RESENDABLE', 'message': 'Only pending invitations can be resent.'}}, status=status.HTTP_400_BAD_REQUEST)
		raw_token = Invitation.generate_token()
		invitation.token_hash = Invitation.hash_token(raw_token)
		invitation.expires_at = timezone.now() + timedelta(days=7)
		invitation.save(update_fields=['token_hash', 'expires_at', 'updated_at'])
		AuditEvent.objects.create(
			event_type=AuditEvent.EventType.INVITATION_SENT,
			actor=request.user,
			details={'invitation_id': invitation.pk, 'role': invitation.role, 'resent': True},
		)
		send_invitation_email(invitation, raw_token)
		return Response({'data': InvitationSerializer(invitation).data, 'message': 'A replacement invitation link has been sent. The previous link is no longer valid.'})


class InvitationRevokeView(APIView):
	permission_classes = (IsActiveAccount, IsTestator)

	@transaction.atomic
	def post(self, request, pk):
		invitation = Invitation.objects.select_for_update().filter(pk=pk, inviter=request.user).first()
		if not invitation:
			return Response({'error': {'code': 'INVITATION_NOT_FOUND', 'message': 'Invitation not found.'}}, status=status.HTTP_404_NOT_FOUND)
		if invitation.status != Invitation.Status.PENDING:
			return Response({'error': {'code': 'INVITATION_NOT_REVOCABLE', 'message': 'Only pending invitations can be revoked.'}}, status=status.HTTP_400_BAD_REQUEST)
		invitation.status = Invitation.Status.REVOKED
		invitation.token_hash = None
		invitation.save(update_fields=['status', 'token_hash', 'updated_at'])
		return Response({'data': {'id': invitation.pk, 'status': invitation.status}, 'message': 'Invitation revoked.'})


class MyCollaborationsView(generics.ListAPIView):
	serializer_class = InvitationSerializer
	permission_classes = (IsActiveAccount,)

	def get_queryset(self):
		return Invitation.objects.filter(
			accepted_user=self.request.user,
			status=Invitation.Status.ACCEPTED,
			will__isnull=False,
		).select_related('inviter', 'accepted_user', 'will')

	def list(self, request, *args, **kwargs):
		serializer = self.get_serializer(self.get_queryset(), many=True)
		return Response({'data': serializer.data})


class GoogleLoginView(APIView):
	permission_classes = (permissions.AllowAny,)
	throttle_scope = 'auth'

	def post(self, request):
		serializer = GoogleIdTokenSerializer(data=request.data)
		if not serializer.is_valid():
			log_audit_event(
				AuditEvent.EventType.LOGIN_FAILED,
				request=request,
				details={'auth_provider': 'google', 'reason': 'invalid_request'},
			)
			return Response(
				{'error': {'code': 'INVALID_GOOGLE_ID_TOKEN', 'message': 'Google ID token is required and must be valid.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		try:
			payload = verify_google_id_token(
				serializer.validated_data['id_token'],
				getattr(settings, 'GOOGLE_OAUTH2_CLIENT_ID', ''),
			)
		except ValueError:
			log_audit_event(
				AuditEvent.EventType.LOGIN_FAILED,
				request=request,
				details={'auth_provider': 'google', 'reason': 'invalid_token'},
			)
			return Response(
				{'error': {'code': 'INVALID_GOOGLE_ID_TOKEN', 'message': 'Google ID token could not be verified.'}},
				status=status.HTTP_401_UNAUTHORIZED,
			)

		email = (payload.get('email') or '').strip().lower()
		google_sub = str(payload.get('sub') or '').strip()
		if not email or not google_sub:
			log_audit_event(
				AuditEvent.EventType.LOGIN_FAILED,
				request=request,
				details={'auth_provider': 'google', 'reason': 'missing_identity_fields'},
			)
			return Response(
				{'error': {'code': 'INVALID_GOOGLE_ID_TOKEN', 'message': 'Google token did not include the required identity fields.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		if payload.get('email_verified') is not True:
			log_audit_event(
				AuditEvent.EventType.LOGIN_FAILED,
				request=request,
				details={'auth_provider': 'google', 'reason': 'unverified_email'},
			)
			return Response(
				{'error': {'code': 'GOOGLE_EMAIL_NOT_VERIFIED', 'message': 'Google email must be verified before login.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		user = User.objects.filter(google_sub=google_sub).first()
		if user is None:
			user = User.objects.filter(email__iexact=email).first()
		if user is not None:
			if user.google_sub == google_sub and user.email.lower() != email.lower():
				log_audit_event(
					AuditEvent.EventType.LOGIN_FAILED,
					request=request,
					target_user=user,
					details={'auth_provider': 'google', 'reason': 'identity_email_conflict'},
				)
				return Response(
					{'error': {'code': 'GOOGLE_ACCOUNT_CONFLICT', 'message': 'This Google identity is linked to a different email address.'}},
					status=status.HTTP_409_CONFLICT,
				)
			if user.google_sub and user.google_sub != google_sub:
				log_audit_event(
					AuditEvent.EventType.LOGIN_FAILED,
					request=request,
					target_user=user,
					details={'auth_provider': 'google', 'reason': 'identity_conflict'},
				)
				return Response(
					{'error': {'code': 'GOOGLE_ACCOUNT_CONFLICT', 'message': 'This Google account is already linked to a different user.'}},
					status=status.HTTP_409_CONFLICT,
				)
			if user.account_status != User.AccountStatus.ACTIVE or not user.email_verified:
				log_audit_event(
					AuditEvent.EventType.LOGIN_FAILED,
					request=request,
					target_user=user,
					details={'auth_provider': 'google', 'reason': 'account_inactive'},
				)
				return Response(
					{'error': {'code': 'ACCOUNT_INACTIVE', 'message': 'Account is not active. Verify the email before continuing.'}},
					status=status.HTTP_401_UNAUTHORIZED,
				)
			try:
				user.google_sub = google_sub
				user.save(update_fields=['google_sub', 'updated_at'])
			except IntegrityError:
				return Response(
					{'error': {'code': 'GOOGLE_ACCOUNT_CONFLICT', 'message': 'This Google account is already linked to a different user.'}},
					status=status.HTTP_409_CONFLICT,
				)
		else:
			user = User.objects.create_user(
				email=email,
				first_name=payload.get('given_name') or 'Google',
				last_name=payload.get('family_name') or 'User',
				password=secrets.token_urlsafe(32),
				google_sub=google_sub,
				role=User.Role.OWNER,
				account_status=User.AccountStatus.PENDING_VERIFICATION,
				email_verified=False,
			)
			user.set_unusable_password()
			user.save(update_fields=['password', 'updated_at'])
			send_email_verification(user)
			log_audit_event(
				AuditEvent.EventType.USER_REGISTERED,
				request=request,
				target_user=user,
				details={'role': user.role, 'registration_source': 'google_login'},
			)
			return Response(
				{
					'data': UserSerializer(user).data,
					'message': 'Account created via Google. Complete email verification before logging in.',
				},
				status=status.HTTP_201_CREATED,
			)

		log_audit_event(
			AuditEvent.EventType.LOGIN_SUCCESS,
			request=request,
			actor=user,
			details={'email': user.email, 'role': user.role, 'auth_provider': 'google'},
		)
		return issue_jwt_response(user, request)


class GoogleLinkView(APIView):
	permission_classes = (IsActiveAccount,)
	wallet_onboarding_exempt = True

	def post(self, request):
		serializer = GoogleIdTokenSerializer(data=request.data)
		if not serializer.is_valid():
			log_audit_event(
				AuditEvent.EventType.LOGIN_FAILED,
				request=request,
				actor=request.user,
				details={'auth_provider': 'google_link', 'reason': 'invalid_request'},
			)
			return Response(
				{'error': {'code': 'INVALID_GOOGLE_ID_TOKEN', 'message': 'Google ID token is required and must be valid.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		try:
			payload = verify_google_id_token(
				serializer.validated_data['id_token'],
				getattr(settings, 'GOOGLE_OAUTH2_CLIENT_ID', ''),
			)
		except ValueError:
			log_audit_event(
				AuditEvent.EventType.LOGIN_FAILED,
				request=request,
				actor=request.user,
				details={'auth_provider': 'google_link', 'reason': 'invalid_token'},
			)
			return Response(
				{'error': {'code': 'INVALID_GOOGLE_ID_TOKEN', 'message': 'Google ID token could not be verified.'}},
				status=status.HTTP_401_UNAUTHORIZED,
			)

		email = (payload.get('email') or '').strip().lower()
		google_sub = str(payload.get('sub') or '').strip()
		if not google_sub or payload.get('email_verified') is not True:
			log_audit_event(
				AuditEvent.EventType.LOGIN_FAILED,
				request=request,
				actor=request.user,
				details={'auth_provider': 'google_link', 'reason': 'invalid_identity'},
			)
			return Response(
				{'error': {'code': 'INVALID_GOOGLE_ID_TOKEN', 'message': 'Google identity could not be verified.'}},
				status=status.HTTP_401_UNAUTHORIZED,
			)
		if email.lower() != request.user.email.lower():
			return Response(
				{'error': {'code': 'GOOGLE_EMAIL_MISMATCH', 'message': 'This Google account is not linked to the signed-in user.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		if payload.get('email_verified') is not True:
			return Response(
				{'error': {'code': 'GOOGLE_EMAIL_NOT_VERIFIED', 'message': 'Google email must be verified before linking.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		if request.user.google_sub and request.user.google_sub != google_sub:
			return Response(
				{'error': {'code': 'GOOGLE_ACCOUNT_CONFLICT', 'message': 'This account is already linked to a different Google account.'}},
				status=status.HTTP_409_CONFLICT,
			)
		if User.objects.filter(google_sub=google_sub).exclude(pk=request.user.pk).exists():
			return Response(
				{'error': {'code': 'GOOGLE_ACCOUNT_CONFLICT', 'message': 'This Google account is already linked to a different user.'}},
				status=status.HTTP_409_CONFLICT,
			)
		if not request.user.email_verified:
			return Response(
				{'error': {'code': 'EMAIL_NOT_VERIFIED', 'message': 'Verify your email before linking a Google account.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		try:
			request.user.google_sub = google_sub
			request.user.save(update_fields=['google_sub', 'updated_at'])
		except IntegrityError:
			return Response(
				{'error': {'code': 'GOOGLE_ACCOUNT_CONFLICT', 'message': 'This Google account is already linked to a different user.'}},
				status=status.HTTP_409_CONFLICT,
			)
		log_audit_event(
			AuditEvent.EventType.LOGIN_SUCCESS,
			request=request,
			actor=request.user,
			details={'email': request.user.email, 'auth_provider': 'google_link'},
		)
		return Response({'data': UserSerializer(request.user).data, 'message': 'Google account linked successfully.'})


class GoogleUnlinkView(APIView):
	permission_classes = (IsActiveAccount,)
	wallet_onboarding_exempt = True

	def post(self, request):
		if not request.user.google_sub:
			return Response(
				{'error': {'code': 'NO_GOOGLE_LINK', 'message': 'This account is not linked to Google.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		request.user.google_sub = None
		request.user.save(update_fields=['google_sub', 'updated_at'])
		log_audit_event(
			AuditEvent.EventType.LOGIN_SUCCESS,
			request=request,
			actor=request.user,
			details={'email': request.user.email, 'auth_provider': 'google_unlink'},
		)
		return Response({'data': UserSerializer(request.user).data, 'message': 'Google account unlinked successfully.'})


class WalletStatusView(APIView):
	permission_classes = (IsActiveAccount,)
	wallet_onboarding_exempt = True

	def get(self, request):
		return Response({'data': UserSerializer(request.user).data['wallet_status']})


class WalletChallengeView(APIView):
	permission_classes = (IsActiveAccount,)
	wallet_onboarding_exempt = True
	throttle_scope = 'auth'

	@transaction.atomic
	def post(self, request):
		serializer = WalletChallengeSerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		try:
			address = normalize_evm_address(serializer.validated_data['address'])
		except ValueError as exc:
			return Response(
				{'error': {'code': 'INVALID_WALLET_ADDRESS', 'message': str(exc)}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		purpose = serializer.validated_data['purpose']
		if request.user.role == User.Role.ADMINISTRATOR:
			return Response(
				{'error': {'code': 'WALLET_NOT_REQUIRED', 'message': 'Administrators are exempt from wallet enrollment.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		if purpose == WalletChallenge.Purpose.LINK:
			if request.user.wallet_identities.filter(is_active=True).exists():
				return Response(
					{'error': {'code': 'WALLET_ALREADY_LINKED', 'message': 'This account already has an active wallet.'}},
					status=status.HTTP_409_CONFLICT,
				)
		else:
			recovery = WalletRecoveryRequest.objects.select_for_update().filter(
				user=request.user,
				status=WalletRecoveryRequest.Status.APPROVED,
			).order_by('-reviewed_at').first()
			if not recovery:
				return Response(
					{'error': {'code': 'RECOVERY_NOT_APPROVED', 'message': 'Wallet replacement or unlinking requires approved recovery.'}},
					status=status.HTTP_403_FORBIDDEN,
				)
			if timezone.now() < recovery.eligible_at:
				return Response(
					{'error': {'code': 'RECOVERY_HOLD_ACTIVE', 'message': 'The 72-hour recovery hold is still active.'}},
					status=status.HTTP_409_CONFLICT,
				)
			if purpose == WalletChallenge.Purpose.REPLACE and address != recovery.requested_address:
				return Response(
					{'error': {'code': 'RECOVERY_ADDRESS_MISMATCH', 'message': 'The requested address does not match the approved recovery.'}},
					status=status.HTTP_400_BAD_REQUEST,
				)
			if purpose == WalletChallenge.Purpose.UNLINK:
				identity = request.user.wallet_identities.filter(is_active=True).first()
				if not identity or address != identity.address:
					return Response(
						{'error': {'code': 'WALLET_ADDRESS_MISMATCH', 'message': 'Unlinking must use the active wallet address.'}},
						status=status.HTTP_400_BAD_REQUEST,
					)

		nonce = secrets.token_urlsafe(32)
		issued_at = timezone.now()
		expires_at = issued_at + timedelta(minutes=10)
		domain = settings.FRONTEND_BASE_URL.rstrip('/').split('//')[-1]
		uri = settings.FRONTEND_BASE_URL.rstrip('/')
		chain_id = settings.INTEGRITY_CHAIN_ID
		message = (
			'WillChain Wallet Identity\n'
			f'Domain: {domain}\n'
			f'URI: {uri}\n'
			f'Address: {address}\n'
			f'Chain ID: {chain_id}\n'
			f'Purpose: {purpose}\n'
			f'Nonce: {nonce}\n'
			f'Issued At: {issued_at.isoformat()}\n'
			f'Expires At: {expires_at.isoformat()}'
		)
		challenge = WalletChallenge.objects.create(
			user=request.user,
			address=address,
			chain_id=chain_id,
			domain=domain,
			uri=uri,
			purpose=purpose,
			nonce_hash=WalletChallenge.hash_nonce(nonce),
			message=message,
			expires_at=expires_at,
		)
		log_audit_event(
			AuditEvent.EventType.WALLET_CHALLENGE_CREATED,
			request=request,
			actor=request.user,
			target_user=request.user,
			details={'address': address, 'chain_id': chain_id, 'purpose': purpose},
		)
		return Response({
			'data': {
				'challenge_id': challenge.pk,
				'address': address,
				'chain_id': chain_id,
				'purpose': purpose,
				'message': message,
				'expires_at': expires_at.isoformat(),
			}
		}, status=status.HTTP_201_CREATED)


class WalletVerifyView(APIView):
	permission_classes = (IsActiveAccount,)
	wallet_onboarding_exempt = True

	def log_challenge_failure(self, request, challenge_id, address, reason):
		log_audit_event(
			AuditEvent.EventType.SECURITY_ALERT,
			request=request,
			actor=request.user,
			target_user=request.user,
			details={
				'event': 'wallet_challenge_verification_rejected',
				'challenge_id': challenge_id,
				'address': address,
				'reason': reason,
			},
		)

	@transaction.atomic
	def post(self, request):
		serializer = WalletVerifySerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		try:
			address = normalize_evm_address(serializer.validated_data['address'])
		except ValueError as exc:
			return Response(
				{'error': {'code': 'INVALID_WALLET_ADDRESS', 'message': str(exc)}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		challenge = WalletChallenge.objects.select_for_update().filter(
			pk=serializer.validated_data['challenge_id'],
			user=request.user,
		).first()
		if not challenge:
			self.log_challenge_failure(
				request,
				serializer.validated_data['challenge_id'],
				address,
				'invalid_or_wrong_user',
			)
			return Response(
				{'error': {'code': 'CHALLENGE_INVALID', 'message': 'The wallet challenge is invalid.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		if challenge.consumed_at:
			self.log_challenge_failure(request, challenge.pk, address, 'already_used')
			return Response(
				{'error': {'code': 'CHALLENGE_ALREADY_USED', 'message': 'The wallet challenge has already been used.'}},
				status=status.HTTP_409_CONFLICT,
			)
		if challenge.expires_at <= timezone.now():
			self.log_challenge_failure(request, challenge.pk, address, 'expired')
			return Response(
				{'error': {'code': 'CHALLENGE_EXPIRED', 'message': 'The wallet challenge has expired.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		if challenge.address != address:
			self.log_challenge_failure(request, challenge.pk, address, 'address_mismatch')
			return Response(
				{'error': {'code': 'CHALLENGE_ADDRESS_MISMATCH', 'message': 'The submitted address does not match the challenge.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		try:
			wallet_type, normalized_address = verify_wallet_signature(
				address,
				challenge.chain_id,
				challenge.message,
				serializer.validated_data['signature'],
			)
		except ValueError as exc:
			log_audit_event(
				AuditEvent.EventType.SECURITY_ALERT,
				request=request,
				actor=request.user,
				target_user=request.user,
				details={'address': address, 'reason': str(exc)},
			)
			return Response(
				{'error': {'code': 'INVALID_WALLET_SIGNATURE', 'message': str(exc)}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		now = timezone.now()
		if challenge.purpose == WalletChallenge.Purpose.LINK:
			if request.user.wallet_identities.filter(is_active=True).exists():
				return Response(
					{'error': {'code': 'WALLET_ALREADY_LINKED', 'message': 'This account already has an active wallet.'}},
					status=status.HTTP_409_CONFLICT,
				)
			identity_chain_id = None if wallet_type == WalletIdentity.WalletType.EOA else challenge.chain_id
			WalletIdentity.objects.create(
				user=request.user,
				address=normalized_address,
				chain_id=identity_chain_id,
				wallet_type=wallet_type,
				verified_at=now,
			)
			event_type = AuditEvent.EventType.WALLET_LINKED
			message = 'Wallet identity linked successfully.'
		elif challenge.purpose == WalletChallenge.Purpose.REPLACE:
			recovery = WalletRecoveryRequest.objects.select_for_update().filter(
				user=request.user,
				status=WalletRecoveryRequest.Status.APPROVED,
				requested_address=normalized_address,
			).order_by('-reviewed_at').first()
			if not recovery or now < recovery.eligible_at:
				return Response(
					{'error': {'code': 'RECOVERY_NOT_READY', 'message': 'Approved recovery is not ready for wallet replacement.'}},
					status=status.HTTP_409_CONFLICT,
				)
			old_wallet = request.user.wallet_identities.filter(is_active=True).first()
			if old_wallet:
				try:
					from apps.workflow.blockchain import (
						WorkflowConfigurationError,
						WorkflowUnavailable,
						revoke_signer,
					)

					revoke_signer(old_wallet.address)
				except (WorkflowConfigurationError, WorkflowUnavailable) as exc:
					return Response(
						{'error': {'code': 'WALLET_REVOCATION_UNAVAILABLE', 'message': str(exc)}},
						status=status.HTTP_503_SERVICE_UNAVAILABLE,
					)
			request.user.wallet_identities.filter(is_active=True).update(is_active=False, revoked_at=now)
			WalletIdentity.objects.create(
				user=request.user,
				address=normalized_address,
				chain_id=None if wallet_type == WalletIdentity.WalletType.EOA else challenge.chain_id,
				wallet_type=wallet_type,
				verified_at=now,
			)
			recovery.status = WalletRecoveryRequest.Status.COMPLETED
			recovery.completed_at = now
			recovery.save(update_fields=['status', 'completed_at'])
			event_type = AuditEvent.EventType.WALLET_REPLACEMENT_STARTED
			message = 'Wallet identity replaced successfully.'
		else:
			recovery = WalletRecoveryRequest.objects.select_for_update().filter(
				user=request.user,
				status=WalletRecoveryRequest.Status.APPROVED,
			).first()
			if not recovery or now < recovery.eligible_at:
				return Response(
					{'error': {'code': 'RECOVERY_NOT_READY', 'message': 'Approved recovery is not ready for wallet unlinking.'}},
					status=status.HTTP_409_CONFLICT,
				)
			old_wallet = request.user.wallet_identities.filter(is_active=True).first()
			if old_wallet:
				try:
					from apps.workflow.blockchain import (
						WorkflowConfigurationError,
						WorkflowUnavailable,
						revoke_signer,
					)

					revoke_signer(old_wallet.address)
				except (WorkflowConfigurationError, WorkflowUnavailable) as exc:
					return Response(
						{'error': {'code': 'WALLET_REVOCATION_UNAVAILABLE', 'message': str(exc)}},
						status=status.HTTP_503_SERVICE_UNAVAILABLE,
					)
			request.user.wallet_identities.filter(is_active=True).update(is_active=False, revoked_at=now)
			recovery.status = WalletRecoveryRequest.Status.COMPLETED
			recovery.completed_at = now
			recovery.save(update_fields=['status', 'completed_at'])
			event_type = AuditEvent.EventType.WALLET_UNLINKED
			message = 'Wallet identity unlinked successfully.'

		challenge.consumed_at = now
		challenge.save(update_fields=['consumed_at'])
		log_audit_event(
			event_type,
			request=request,
			actor=request.user,
			target_user=request.user,
			details={'address': normalized_address, 'wallet_type': wallet_type, 'chain_id': challenge.chain_id},
		)
		return Response({'data': UserSerializer(request.user).data, 'message': message})


class WalletRecoveryRequestView(APIView):
	permission_classes = (IsActiveAccount,)
	wallet_onboarding_exempt = True

	@transaction.atomic
	def post(self, request):
		if request.user.role == User.Role.ADMINISTRATOR:
			return Response(
				{'error': {'code': 'WALLET_NOT_REQUIRED', 'message': 'Administrators are exempt from wallet recovery.'}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		serializer = WalletRecoveryRequestSerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		try:
			address = normalize_evm_address(serializer.validated_data['requested_address'])
		except ValueError as exc:
			return Response(
				{'error': {'code': 'INVALID_WALLET_ADDRESS', 'message': str(exc)}},
				status=status.HTTP_400_BAD_REQUEST,
			)
		user = User.objects.select_for_update().get(pk=request.user.pk)
		if user.wallet_recovery_requests.filter(
			status__in=(WalletRecoveryRequest.Status.PENDING, WalletRecoveryRequest.Status.APPROVED),
		).exists():
			return Response(
				{'error': {'code': 'RECOVERY_REQUEST_EXISTS', 'message': 'A recovery request is already pending or approved.'}},
				status=status.HTTP_409_CONFLICT,
			)
		try:
			with transaction.atomic():
				recovery = WalletRecoveryRequest.objects.create(
					user=user,
					requested_address=address,
					reason=serializer.validated_data.get('reason', ''),
					eligible_at=timezone.now(),
				)
				recovery.eligible_at = recovery.requested_at + timedelta(hours=72)
				recovery.save(update_fields=['eligible_at'])
		except IntegrityError:
			return Response(
				{'error': {'code': 'RECOVERY_REQUEST_EXISTS', 'message': 'A recovery request is already pending or approved.'}},
				status=status.HTTP_409_CONFLICT,
			)
		log_audit_event(
			AuditEvent.EventType.WALLET_RECOVERY_REQUESTED,
			request=request,
			actor=request.user,
			target_user=request.user,
			details={'requested_address': address, 'eligible_at': recovery.eligible_at.isoformat()},
		)
		return Response({
			'data': {
				'id': recovery.pk,
				'status': recovery.status,
				'requested_address': recovery.requested_address,
				'requested_at': recovery.requested_at.isoformat(),
				'eligible_at': recovery.eligible_at.isoformat(),
			},
			'message': 'Wallet recovery request submitted. The 72-hour hold is now active.',
		}, status=status.HTTP_201_CREATED)


class WalletRecoveryReviewView(APIView):
	permission_classes = (IsActiveAccount, IsAdministrator)

	@transaction.atomic
	def post(self, request, pk):
		serializer = WalletRecoveryReviewSerializer(data=request.data)
		serializer.is_valid(raise_exception=True)
		recovery = WalletRecoveryRequest.objects.select_for_update().filter(pk=pk).first()
		if not recovery:
			return Response(
				{'error': {'code': 'RECOVERY_REQUEST_NOT_FOUND', 'message': 'Recovery request not found.'}},
				status=status.HTTP_404_NOT_FOUND,
			)
		if recovery.status != WalletRecoveryRequest.Status.PENDING:
			return Response(
				{'error': {'code': 'RECOVERY_ALREADY_REVIEWED', 'message': 'Recovery has already been reviewed.'}},
				status=status.HTTP_409_CONFLICT,
			)
		if recovery.user_id == request.user.pk:
			return Response(
				{'error': {'code': 'SELF_REVIEW_FORBIDDEN', 'message': 'Administrators cannot review their own recovery request.'}},
				status=status.HTTP_403_FORBIDDEN,
			)
		action = serializer.validated_data['action']
		now = timezone.now()
		if action == WalletRecoveryRequest.Status.APPROVED and now < recovery.eligible_at:
			return Response(
				{'error': {'code': 'RECOVERY_HOLD_ACTIVE', 'message': 'The 72-hour recovery hold must complete before approval.'}},
				status=status.HTTP_409_CONFLICT,
			)
		recovery.status = action
		recovery.reviewed_by = request.user
		recovery.reviewed_at = now
		recovery.review_notes = serializer.validated_data.get('review_notes', '')
		recovery.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_notes'])
		log_audit_event(
			AuditEvent.EventType.WALLET_RECOVERY_REVIEWED,
			request=request,
			actor=request.user,
			target_user=recovery.user,
			details={'recovery_id': recovery.pk, 'action': action},
		)
		return Response({
			'data': {
				'id': recovery.pk,
				'status': recovery.status,
				'reviewed_at': recovery.reviewed_at.isoformat(),
				'eligible_at': recovery.eligible_at.isoformat(),
			},
			'message': 'Wallet recovery decision recorded.',
		})


class AcceptInvitationView(APIView):
	permission_classes = (permissions.AllowAny,)
	throttle_scope = 'invitation_public'

	def get(self, request, role_slug=None, token=None):
		token = token or request.query_params.get('token', '')
		if not isinstance(token, str) or not token:
			return Response({'error': {'code': 'INVALID_INVITATION', 'message': 'This invitation link is invalid or unavailable.'}}, status=status.HTTP_400_BAD_REQUEST)
		invitation = Invitation.objects.select_related('inviter').filter(
			token_hash=Invitation.hash_token(token),
		).first()
		expected_role = PUBLIC_INVITATION_ROLES.get(role_slug) if role_slug else None
		if not invitation or (role_slug and not expected_role) or (expected_role and invitation.role != expected_role):
			return Response({'error': {'code': 'INVALID_INVITATION', 'message': 'This invitation link is invalid or unavailable.'}}, status=status.HTTP_400_BAD_REQUEST)

		if not invitation.is_valid():
			if invitation.status == Invitation.Status.PENDING and invitation.expires_at <= timezone.now():
				invitation.status = Invitation.Status.EXPIRED
				invitation.save(update_fields=['status', 'updated_at'])
			return Response({'error': {'code': 'INVITATION_UNAVAILABLE', 'message': 'This invitation has expired, been revoked, or already been used.'}}, status=status.HTTP_400_BAD_REQUEST)

		return Response({'data': {
			'email': invitation.email,
			'first_name': invitation.first_name,
			'last_name': invitation.last_name,
			'role': invitation.role,
			'role_display': invitation.get_role_display(),
			'inviter_name': f'{invitation.inviter.first_name} {invitation.inviter.last_name}'.strip() or 'WillChain member',
			'will_title': invitation.will.title if invitation.will_id else None,
			'account_exists': User.objects.filter(email__iexact=invitation.email).exists(),
		}})

	@transaction.atomic
	def post(self, request, role_slug=None, token=None):
		token = token or request.data.get('token')
		if not isinstance(token, str) or not token:
			return Response({'error': {'code': 'INVALID_INVITATION', 'message': 'Invitation is invalid or expired.'}}, status=status.HTTP_400_BAD_REQUEST)
		invitation = Invitation.objects.select_for_update().filter(token_hash=Invitation.hash_token(token)).first()
		expected_role = PUBLIC_INVITATION_ROLES.get(role_slug) if role_slug else None
		if not invitation or not invitation.is_valid() or (role_slug and not expected_role) or (expected_role and invitation.role != expected_role):
			return Response({'error': {'code': 'INVALID_INVITATION', 'message': 'Invitation is invalid or expired.'}}, status=status.HTTP_400_BAD_REQUEST)
		if invitation.role == Invitation.RoleChoices.BENEFICIARY:
			return Response({'error': {'code': 'DEDICATED_BENEFICIARY_FLOW', 'message': 'Use the beneficiary invitation workflow for this invitation.'}}, status=status.HTTP_400_BAD_REQUEST)
		if request.data.get('action') == 'RESEND_VERIFICATION':
			user = User.objects.filter(email__iexact=invitation.email).first()
			if not user:
				return Response(
					{'error': {
						'code': 'ACCOUNT_NOT_REGISTERED',
						'message': 'No account exists for this invitation yet. Create an account with the full invited email; no verification email was sent.',
					}},
					status=status.HTTP_409_CONFLICT,
				)
			if user.account_status == User.AccountStatus.PENDING_VERIFICATION and not user.email_verified:
				send_email_verification(user, invitation_token=token, invitation_role=role_slug or ('lawyer' if invitation.role == Invitation.RoleChoices.LAWYER_VERIFIER else 'witness'))
				return Response({
					'data': None,
					'verification_sent': True,
					'message': 'A verification email has been sent to the invited address.',
				})
			if user.account_status == User.AccountStatus.ACTIVE and user.email_verified:
				return Response({
					'data': None,
					'verification_sent': False,
					'message': 'This invited account is already verified. No verification email was sent. Sign in with the invited email to accept the invitation.',
				})
			return Response(
				{'error': {
					'code': 'ACCOUNT_NOT_VERIFIABLE',
					'message': 'This account cannot be verified through the invitation link. Contact support.',
				}},
				status=status.HTTP_400_BAD_REQUEST,
			)

		if request.user and request.user.is_authenticated:
			if request.user.email.lower() != invitation.email.lower():
				raise PermissionDenied('This invitation belongs to a different account.')
			if request.user.account_status != User.AccountStatus.ACTIVE or not request.user.email_verified:
				raise PermissionDenied('Verify and activate your account before accepting this invitation.')
			if (
				request.user.role != User.Role.ADMINISTRATOR
				and not request.user.wallet_identities.filter(is_active=True).exists()
			):
				raise PermissionDenied('Complete wallet identity enrollment before accepting this invitation.')
			user = request.user
			invitation.accepted_user = user
			invitation.status = Invitation.Status.ACCEPTED
			invitation.accepted_at = timezone.now()
			invitation.token_hash = None
			invitation.save(update_fields=['accepted_user', 'status', 'accepted_at', 'token_hash', 'updated_at'])
			AuditEvent.objects.create(
				event_type=AuditEvent.EventType.INVITATION_ACCEPTED,
				actor=user,
				target_user=user,
				details={'invitation_id': invitation.pk, 'invited_role': invitation.role},
			)
			return Response({'data': UserSerializer(user).data, 'message': 'Will-specific collaborator invitation accepted. Your workspace is available according to its role and verification permissions.'})

		email = request.data.get('email')
		if not isinstance(email, str) or email.strip().lower() != invitation.email.lower():
			return Response({'error': {'code': 'INVALID_INVITATION', 'message': 'Invitation or registration details are invalid.'}}, status=status.HTTP_400_BAD_REQUEST)
		existing_user = User.objects.filter(email__iexact=invitation.email).first()
		if existing_user:
			return Response({'error': {'code': 'ACCOUNT_EXISTS', 'message': 'Sign in with the invited email to accept this invitation.'}}, status=status.HTTP_409_CONFLICT)
		registration_data = {
			'email': invitation.email,
			'first_name': request.data.get('first_name') or invitation.first_name or 'Invited',
			'last_name': request.data.get('last_name') or invitation.last_name or 'Member',
			'phone_number': request.data.get('phone_number', ''),
			'password': request.data.get('password'),
			'password_confirmation': request.data.get('password_confirmation'),
		}
		serializer = RegistrationSerializer(data=registration_data, context={'registration_role': invitation.role})
		serializer.is_valid(raise_exception=True)
		user = serializer.save()
		AuditEvent.objects.create(
			event_type=AuditEvent.EventType.USER_REGISTERED,
			target_user=user,
			details={'role': user.role, 'registration_source': 'collaborator_invitation'},
		)
		send_email_verification(user, invitation_token=token, invitation_role=role_slug or ('lawyer' if invitation.role == Invitation.RoleChoices.LAWYER_VERIFIER else 'witness'))
		return Response({
			'data': UserSerializer(user).data,
			'message': 'Account created. Verify your email, sign in, and reopen this link to accept the invitation.',
		}, status=status.HTTP_201_CREATED)
