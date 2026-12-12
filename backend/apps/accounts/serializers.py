from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from rest_framework import serializers

from apps.wills.models import Will

from .models import Invitation, User


class UserSerializer(serializers.ModelSerializer):
    wallet_status = serializers.SerializerMethodField()

    def get_wallet_status(self, obj):
        identity = obj.wallet_identities.filter(is_active=True).first()
        pending_recovery = obj.wallet_recovery_requests.filter(status='PENDING').first()
        return {
            'required': obj.role != User.Role.ADMINISTRATOR,
            'linked': identity is not None,
            'address': identity.address if identity else None,
            'wallet_type': identity.wallet_type if identity else None,
            'chain_id': identity.chain_id if identity else None,
            'recovery_pending': pending_recovery is not None,
        }

    class Meta:
        model = User
        fields = (
            'id',
            'email',
            'first_name',
            'last_name',
            'phone_number',
            'avatar',
            'google_sub',
            'role',
            'account_status',
            'email_verified',
            'created_at',
            'updated_at',
            'wallet_status',
        )
        read_only_fields = (
            'id',
            'email',
            'google_sub',
            'role',
            'account_status',
            'email_verified',
            'created_at',
            'updated_at',
            'wallet_status',
        )

    def validate_avatar(self, value):
        if value:
            max_size = 5 * 1024 * 1024  # 5MB
            if value.size > max_size:
                raise serializers.ValidationError('Avatar file size cannot exceed 5MB.')
            import os
            ext = os.path.splitext(value.name)[1].lower()
            if ext not in ('.jpg', '.jpeg', '.png', '.webp'):
                raise serializers.ValidationError('Only JPG, PNG, and WebP images are allowed.')
        return value


class RegistrationSerializer(serializers.Serializer):
    email = serializers.EmailField()
    first_name = serializers.CharField(max_length=150)
    last_name = serializers.CharField(max_length=150)
    phone_number = serializers.CharField(max_length=30, required=False, allow_blank=True)
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    password_confirmation = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError('Unable to create an account with these details.')
        return value.lower()

    def validate(self, attrs):
        if attrs['password'] != attrs['password_confirmation']:
            raise serializers.ValidationError({'password_confirmation': 'Passwords do not match.'})
        validate_password(attrs['password'])
        return attrs

    def create(self, validated_data):
        validated_data.pop('password_confirmation')
        password = validated_data.pop('password')
        role = self.context.get('registration_role', User.Role.OWNER)
        return User.objects.create_user(password=password, role=role, **validated_data)


class LoginSerializer(serializers.Serializer):
    email = serializers.EmailField()
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    invitation_token = serializers.CharField(required=False, write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        user = authenticate(email=attrs['email'].lower(), password=attrs['password'])
        if not user or user.account_status != User.AccountStatus.ACTIVE or not user.email_verified:
            raise serializers.ValidationError('Invalid credentials or inactive account.')
        invitation_token = attrs.get('invitation_token')
        if invitation_token:
            invitation = Invitation.objects.filter(
                token_hash=Invitation.hash_token(invitation_token),
                email__iexact=user.email,
            ).first()
            if not invitation or not invitation.is_valid():
                raise serializers.ValidationError({'invitation_token': 'Invitation is invalid or expired.'})
        attrs['user'] = user
        return attrs


class GoogleIdTokenSerializer(serializers.Serializer):
    id_token = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        value = attrs.get('id_token', '')
        if not value:
            raise serializers.ValidationError({'id_token': 'Google ID token is required.'})
        attrs['id_token'] = value
        return attrs


class WalletChallengeSerializer(serializers.Serializer):
    address = serializers.CharField(max_length=42)
    purpose = serializers.ChoiceField(
        choices=(('LINK', 'Link wallet'), ('REPLACE', 'Replace wallet'), ('UNLINK', 'Unlink wallet')),
        required=False,
        default='LINK',
    )


class WalletVerifySerializer(serializers.Serializer):
    challenge_id = serializers.IntegerField(min_value=1)
    address = serializers.CharField(max_length=42)
    signature = serializers.CharField(max_length=132)


class WalletRecoveryRequestSerializer(serializers.Serializer):
    requested_address = serializers.CharField(max_length=42)
    reason = serializers.CharField(max_length=2000, required=False, allow_blank=True)


class WalletRecoveryReviewSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=(('APPROVED', 'Approve'), ('REJECTED', 'Reject')))
    review_notes = serializers.CharField(max_length=2000, required=False, allow_blank=True)


class ChangePasswordSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password_confirmation = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        user = self.context['request'].user
        if not user.check_password(attrs['current_password']):
            raise serializers.ValidationError({'current_password': 'Current password is incorrect.'})
        if attrs['new_password'] != attrs['new_password_confirmation']:
            raise serializers.ValidationError({'new_password_confirmation': 'Passwords do not match.'})
        validate_password(attrs['new_password'], user)
        return attrs


class ForgotPasswordSerializer(serializers.Serializer):
    email = serializers.EmailField()


class ResetPasswordSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password_confirmation = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        if attrs['new_password'] != attrs['new_password_confirmation']:
            raise serializers.ValidationError({'new_password_confirmation': 'Passwords do not match.'})
        try:
            user_id = force_str(urlsafe_base64_decode(attrs['uid']))
            user = User.objects.get(pk=user_id)
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            raise serializers.ValidationError('Invalid password reset request.')

        if not default_token_generator.check_token(user, attrs['token']):
            raise serializers.ValidationError('Invalid or expired password reset token.')

        validate_password(attrs['new_password'], user)
        attrs['user'] = user
        return attrs


class VerifyEmailSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()


class InvitationAcceptedUserSerializer(serializers.ModelSerializer):
    class Meta:
        model = User
        fields = ('first_name', 'last_name', 'avatar')
        read_only_fields = fields


class InvitationSerializer(serializers.ModelSerializer):
    inviter_email = serializers.ReadOnlyField(source='inviter.email')
    accepted_user_profile = InvitationAcceptedUserSerializer(source='accepted_user', read_only=True)
    will_title = serializers.CharField(source='will.title', read_only=True)
    will = serializers.PrimaryKeyRelatedField(queryset=Will.objects.all())

    class Meta:
        model = Invitation
        fields = (
            'id',
            'inviter_email',
            'email',
            'first_name',
            'last_name',
            'accepted_user_profile',
            'role',
            'will',
            'will_title',
            'status',
            'message',
            'expires_at',
            'created_at',
        )
        read_only_fields = ('id', 'inviter_email', 'will_title', 'status', 'expires_at', 'created_at')

    def validate_role(self, value):
        if value not in (Invitation.RoleChoices.WITNESS, Invitation.RoleChoices.LAWYER_VERIFIER):
            raise serializers.ValidationError('Use the will beneficiary invitation workflow for beneficiaries.')
        return value

    def validate(self, attrs):
        request = self.context.get('request')
        email = attrs['email'].lower()
        will = attrs['will']
        if request and will.owner_id != request.user.pk:
            raise serializers.ValidationError({'will': 'Choose a will owned by your account.'})
        if will.status == Will.Status.ARCHIVED:
            raise serializers.ValidationError({'will': 'Archived wills cannot receive collaborator invitations.'})
        if request and request.user.email.lower() == email:
            raise serializers.ValidationError({'email': 'You cannot invite yourself.'})
        if User.objects.filter(
            email__iexact=email,
            role__in=(User.Role.OWNER, User.Role.MEMBER),
        ).exists():
            raise serializers.ValidationError({
                'email': 'This email belongs to a will owner account. Invite a different email for this role.'
            })
        if Invitation.objects.filter(
            inviter=request.user if request else None,
            will=will,
            email__iexact=email,
            status=Invitation.Status.PENDING,
        ).exists():
            raise serializers.ValidationError({'email': 'A pending invitation already exists for this email and will.'})
        attrs['email'] = email
        return attrs

    def create(self, validated_data):
        validated_data['inviter'] = self.context['request'].user
        raw_token = Invitation.generate_token() 
        validated_data['token_hash'] = Invitation.hash_token(raw_token)
        invitation = super().create(validated_data)
        self.context['raw_invitation_token'] = raw_token
        return invitation