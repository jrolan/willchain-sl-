"""
Serializers for Module 5: Verification & Legal Workflow.

Protects against will-content and title exposure:
  - `will` is exposed solely as a PrimaryKeyRelatedField (ID only).
  - `storage_key` is strictly excluded from all serializers.
  - `AssignedLawyerPublicSerializer` is a plain `Serializer` exposing only `display_name` and `assigned_at`.
  - `Module8StatusSerializer` is a plain read-only boundary serializer exposing only 5 minimal fields.
"""

from rest_framework import serializers

from apps.accounts.models import Invitation, User
from apps.beneficiaries.models import BeneficiaryAllocation
from apps.wills.models import Will

from .models import (
    CaseEvidence,
    CaseWitnessConfirmation,
    CaseStatusHistory,
    EligibilityAssessment,
    VerificationCase,
    WillDisclosureAuthorization,
)


class AssignedLawyerPublicSerializer(serializers.Serializer):
    """
    Plain DRF Serializer (NOT a ModelSerializer) to prevent accidental field leakage.
    Exposes only display_name and assigned_at.
    """
    display_name = serializers.SerializerMethodField()
    assigned_at = serializers.DateTimeField(read_only=True)

    def get_display_name(self, obj):
        if not obj:
            return None
        # obj is a User instance
        full_name = f'{obj.first_name} {obj.last_name}'.strip()
        return full_name or 'Assigned Legal Verifier'


class CaseStatusHistorySerializer(serializers.ModelSerializer):
    """Read-only serializer for append-only case status timeline."""
    actor_role = serializers.SerializerMethodField()

    class Meta:
        model = CaseStatusHistory
        fields = (
            'id',
            'from_status',
            'to_status',
            'actor_role',
            'notes',
            'created_at',
        )
        read_only_fields = fields

    def get_actor_role(self, obj):
        if obj.actor:
            return obj.actor.role
        return None


class CaseEvidenceSerializer(serializers.ModelSerializer):
    """
    Read-only serializer for CaseEvidence metadata.
    storage_key is NEVER included here.
    """
    uploaded_by_name = serializers.SerializerMethodField()
    ocr_status = serializers.SerializerMethodField()

    class Meta:
        model = CaseEvidence
        fields = (
            'id',
            'evidence_type',
            'description',
            'original_filename',
            'media_type',
            'file_size',
            'checksum_sha256',
            'sufficiency_flag',
            'review_status',
            'review_reason',
            'reviewed_by',
            'reviewed_at',
            'uploaded_by_name',
            'ocr_status',
            'created_at',
        )
        read_only_fields = fields

    def get_ocr_status(self, obj):
        ocr = getattr(obj, 'ocr_record', None)
        return ocr.status if ocr else None

    def get_uploaded_by_name(self, obj):
        if not obj.uploaded_by:
            return None
        return f'{obj.uploaded_by.first_name} {obj.uploaded_by.last_name}'.strip() or 'Authorized user'


class CaseWitnessConfirmationSerializer(serializers.ModelSerializer):
    witness_name = serializers.SerializerMethodField()

    class Meta:
        model = CaseWitnessConfirmation
        fields = ('id', 'witness_name', 'status', 'statement', 'requested_at', 'responded_at')
        read_only_fields = fields

    def get_witness_name(self, obj):
        return f'{obj.witness.first_name} {obj.witness.last_name}'.strip() or 'Assigned witness'


class MyWitnessConfirmationSerializer(serializers.ModelSerializer):
    case_id = serializers.IntegerField(read_only=True)
    will_title = serializers.CharField(source='case.will.title', read_only=True)
    owner_name = serializers.SerializerMethodField()

    class Meta:
        model = CaseWitnessConfirmation
        fields = ('id', 'case_id', 'will_title', 'owner_name', 'status', 'statement', 'requested_at', 'responded_at')
        read_only_fields = fields

    def get_owner_name(self, obj):
        owner = obj.case.will.owner
        return f'{owner.first_name} {owner.last_name}'.strip() or 'Will owner'


class WitnessConfirmationInputSerializer(serializers.Serializer):
    decision = serializers.ChoiceField(choices=(
        CaseWitnessConfirmation.Status.CONFIRMED,
        CaseWitnessConfirmation.Status.DISPUTED,
    ))
    statement = serializers.CharField(required=False, allow_blank=True, max_length=5000, default='')

    def validate(self, attrs):
        if attrs['decision'] == CaseWitnessConfirmation.Status.DISPUTED and not attrs['statement'].strip():
            raise serializers.ValidationError({'statement': 'A statement is required to dispute the confirmation request.'})
        return attrs


class EvidenceReviewSerializer(serializers.Serializer):
    review_status = serializers.ChoiceField(choices=CaseEvidence.ReviewStatus.choices)
    reason = serializers.CharField(required=False, allow_blank=True, max_length=5000, default='')

    def validate(self, attrs):
        if (
            attrs['review_status'] in {
                CaseEvidence.ReviewStatus.REJECTED,
                CaseEvidence.ReviewStatus.ADDITIONAL_INFORMATION_REQUIRED,
            }
            and not attrs['reason'].strip()
        ):
            raise serializers.ValidationError({'reason': 'A reason is required for this review status.'})
        return attrs

class WillDisclosureAuthorizationSerializer(serializers.ModelSerializer):
    """Read-only metadata for pre-death will copy disclosure."""
    class Meta:
        model = WillDisclosureAuthorization
        fields = (
            'id',
            'original_filename',
            'media_type',
            'file_size',
            'checksum_sha256',
            'is_active',
            'revoked_at',
            'created_at',
        )
        read_only_fields = fields


class EligibilityAssessmentSerializer(serializers.ModelSerializer):
    """Read-only assessment representation."""
    assessed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = EligibilityAssessment
        fields = (
            'id',
            'is_eligible',
            'notes',
            'assessed_at',
            'assessed_by_name',
        )
        read_only_fields = fields

    def get_assessed_by_name(self, obj):
        if obj.assessed_by:
            return f'{obj.assessed_by.first_name} {obj.assessed_by.last_name}'.strip()
        return None


class VerificationCaseSerializer(serializers.ModelSerializer):
    """
    Read-only detailed case serializer.
    Protects privacy:
      - `will` is primary key only (no title, no content).
      - `assigned_lawyer_display` uses AssignedLawyerPublicSerializer.
      - nested evidence, status_history, disclosure_authorization, eligibility_assessment.
    """
    will = serializers.PrimaryKeyRelatedField(read_only=True)
    assigned_lawyer_display = serializers.SerializerMethodField()
    assigned_lawyer_id = serializers.IntegerField(read_only=True)
    initiator_id = serializers.IntegerField(read_only=True)
    evidence = CaseEvidenceSerializer(many=True, read_only=True)
    status_history = CaseStatusHistorySerializer(many=True, read_only=True)
    disclosure_authorization = WillDisclosureAuthorizationSerializer(read_only=True)
    eligibility_assessment = EligibilityAssessmentSerializer(read_only=True)
    submitted_at = serializers.DateTimeField(read_only=True)
    witness_confirmation_summary = serializers.SerializerMethodField()
    will_title = serializers.SerializerMethodField()
    will_owner_display_name = serializers.SerializerMethodField()

    class Meta:
        model = VerificationCase
        fields = (
            'id',
            'will',
            'will_title',
            'will_owner_display_name',
            'initiator_id',
            'case_type',
            'submission_type',
            'status',
            'claimed_executor_basis',
            'decision_notes',
            'information_request_notes',
            'submitted_at',
            'witness_confirmation_summary',
            'assigned_lawyer_display',
            'assigned_lawyer_id',
            'evidence',
            'status_history',
            'disclosure_authorization',
            'eligibility_assessment',
            'linked_prior_case',
            'created_at',
            'updated_at',
        )
        read_only_fields = fields

    def get_assigned_lawyer_display(self, obj):
        if not obj.assigned_lawyer:
            return None
        serializer = AssignedLawyerPublicSerializer(
            instance=obj.assigned_lawyer,
            context={'assigned_at': obj.assigned_at},
        )
        data = serializer.data
        data['assigned_at'] = obj.assigned_at
        return data

    def get_witness_confirmation_summary(self, obj):
        confirmations = obj.witness_confirmations.all()
        assigned = Invitation.objects.filter(
            will_id=obj.will_id,
            role=Invitation.RoleChoices.WITNESS,
            status=Invitation.Status.ACCEPTED,
            accepted_user__account_status=User.AccountStatus.ACTIVE,
            accepted_user__email_verified=True,
        ).count() if obj.will_id else 0
        confirmed = confirmations.filter(status=CaseWitnessConfirmation.Status.CONFIRMED).count()
        disputed = confirmations.filter(status=CaseWitnessConfirmation.Status.DISPUTED).count()
        return {
            'assigned': assigned,
            'confirmed': confirmed,
            'pending': max(assigned - confirmed - disputed, 0),
            'disputed': disputed,
        }

    def get_will_title(self, obj):
        return obj.will.title if obj.will_id else None

    def get_will_owner_display_name(self, obj):
        if not obj.will_id:
            return None
        owner = obj.will.owner
        return f'{owner.first_name} {owner.last_name}'.strip() or 'Will owner'


class VerificationCaseCreateSerializer(serializers.Serializer):
    """Input serializer for initiating a new verification case."""
    will = serializers.PrimaryKeyRelatedField(
        queryset=Will.objects.all(),
        required=False,
        allow_null=True,
    )
    case_type = serializers.ChoiceField(choices=VerificationCase.CaseType.choices)
    submission_type = serializers.ChoiceField(choices=VerificationCase.SubmissionType.choices)
    claimed_executor_basis = serializers.CharField(
        max_length=512,
        required=False,
        allow_blank=True,
        default='',
    )
    linked_prior_case = serializers.PrimaryKeyRelatedField(
        queryset=VerificationCase.objects.all(),
        required=False,
        allow_null=True,
    )

    def validate(self, attrs):
        case_type = attrs.get('case_type')
        submission_type = attrs.get('submission_type')
        will = attrs.get('will')

        if submission_type == VerificationCase.SubmissionType.OWNER_INITIATED:
            if not will:
                raise serializers.ValidationError({'will': 'A finalized will is required for pre-death review.'})
            if case_type != VerificationCase.CaseType.PRE_DEATH_REVIEW:
                raise serializers.ValidationError({'case_type': 'Owner-initiated case must be PRE_DEATH_REVIEW.'})

        elif submission_type == VerificationCase.SubmissionType.BENEFICIARY_CLAIM:
            if not will:
                raise serializers.ValidationError({'will': 'A finalized will is required for beneficiary claims.'})
            if case_type != VerificationCase.CaseType.POST_DEATH_VERIFY:
                raise serializers.ValidationError({'case_type': 'Beneficiary claim must be POST_DEATH_VERIFY.'})

        elif submission_type == VerificationCase.SubmissionType.CLAIMED_EXECUTOR:
            if case_type != VerificationCase.CaseType.POST_DEATH_VERIFY:
                raise serializers.ValidationError({'case_type': 'Claimed executor case must be POST_DEATH_VERIFY.'})

        elif submission_type == VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED:
            if not will:
                raise serializers.ValidationError({'will': 'A finalized will is required for legal verifier cases.'})
            if case_type != VerificationCase.CaseType.POST_DEATH_VERIFY:
                raise serializers.ValidationError({'case_type': 'Legal verifier case must be POST_DEATH_VERIFY.'})

        return attrs


class EvidenceUploadSerializer(serializers.Serializer):
    """Input serializer for evidence upload."""
    evidence_type = serializers.ChoiceField(choices=CaseEvidence.EvidenceType.choices)
    description = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')
    file = serializers.FileField(required=True)


class DecisionSerializer(serializers.Serializer):
    """Input serializer for lawyer decision recording."""
    decision = serializers.ChoiceField(choices=[
        VerificationCase.Status.APPROVED,
        VerificationCase.Status.REJECTED,
    ])
    notes = serializers.CharField(required=True, allow_blank=False, max_length=5000)


class InformationRequestSerializer(serializers.Serializer):
    """Input serializer for requesting additional info from claimant."""
    notes = serializers.CharField(required=True, allow_blank=False)


class EligibilityAssessmentInputSerializer(serializers.Serializer):
    """Input serializer for assessing claimed executor eligibility."""
    is_eligible = serializers.BooleanField(required=True)
    notes = serializers.CharField(required=False, allow_blank=True, default='')


class LawyerAssignmentSerializer(serializers.Serializer):
    """Input serializer for assigning a lawyer to a case."""
    lawyer_id = serializers.IntegerField(required=True)


class InvitedLawyerAssignmentSerializer(serializers.Serializer):
    invitation_id = serializers.IntegerField(required=True)


class Module8StatusSerializer(serializers.Serializer):
    """
    Read-only status representation for Module 8 boundary.
    Strictly exposes only 5 fields:
      case_id, will_id, case_type, status, approved_at.
    """
    case_id = serializers.IntegerField()
    will_id = serializers.IntegerField()
    case_type = serializers.CharField()
    status = serializers.CharField()
    approved_at = serializers.DateTimeField(allow_null=True)


class BeneficiaryAllocationReviewSerializer(serializers.Serializer):
    review_status = serializers.ChoiceField(choices=('VERIFIED', 'WITHHELD'))


class BeneficiaryWillEntryReviewSerializer(serializers.Serializer):
    review_status = serializers.ChoiceField(choices=('VERIFIED', 'WITHHELD'))


class LawyerBeneficiaryAllocationSerializer(serializers.ModelSerializer):
    beneficiary_name = serializers.CharField(source='beneficiary.full_name', read_only=True)

    class Meta:
        model = BeneficiaryAllocation
        fields = (
            'id',
            'beneficiary_name',
            'allocation_type',
            'description',
            'amount',
            'currency_code',
            'percentage',
            'review_status',
            'reviewed_at',
        )
        read_only_fields = fields


class BeneficiaryReleaseAuthorizationSerializer(serializers.Serializer):
    allocation_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        max_length=100,
    )


class BeneficiaryWillContentReleaseAuthorizationSerializer(serializers.Serializer):
    beneficiary_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        allow_empty=False,
        max_length=100,
    )


class LawyerBeneficiaryWillContentSerializer(serializers.Serializer):
    beneficiary_id = serializers.IntegerField()
    full_name = serializers.CharField(allow_blank=True)
    recipient_email = serializers.EmailField()
    relationship_type = serializers.CharField()
    eligible = serializers.BooleanField()
    reason = serializers.CharField(allow_blank=True)
    beneficiary_entries = serializers.ListField(child=serializers.DictField())
    gifts = serializers.ListField(child=serializers.DictField())
    review_status = serializers.CharField()
    reviewed_at = serializers.DateTimeField(allow_null=True)
    release_id = serializers.IntegerField(allow_null=True)
    release_status = serializers.CharField(allow_null=True)
    notification_status = serializers.CharField(allow_null=True)


class BeneficiaryReleaseStatusSerializer(serializers.Serializer):
    release_id = serializers.IntegerField()
    allocation_id = serializers.IntegerField(allow_null=True)
    allocation_type = serializers.CharField(allow_null=True)
    beneficiary_id = serializers.IntegerField(allow_null=True)
    status = serializers.CharField()
    notification_status = serializers.CharField(allow_null=True)
    authorized_at = serializers.DateTimeField()
