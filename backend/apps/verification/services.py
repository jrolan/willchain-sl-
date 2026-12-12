"""
Business logic services for Module 5: Verification & Legal Workflow.

# LQ-1: Under Sierra Leone law, what document(s) constitute sufficient proof
#        of executor authority? The minimum evidence standard for CLAIMED_EXECUTOR
#        cases is unresolved and requires confirmation from a qualified legal adviser
#        before this case type is activated in production.
#
# LQ-2: Is a pre-death review approval of any legal significance under Sierra Leone
#        law? The system currently treats it as a professional opinion only, with no
#        release authority. Confirmation required.
#
# LQ-3: Should the system enforce a cooling-off period between a rejected case and
#        a new case from the same initiator? Architecture report mandates no cooling-
#        off (OD-4 Decision), but this is a policy question for the project owner.
#
# LQ-4: Does GDPR or Sierra Leone data-protection law impose a maximum retention
#        period on evidence files after a case reaches a terminal state? If so, the
#        storage design may need revision.
#
# LQ-5: Is there a legal requirement that the assigned verifier be a member of the
#        Sierra Leone Bar Association or hold a specific professional qualification?
#        The system does not verify credentials beyond the LAWYER_VERIFIER role flag.
"""

from datetime import timedelta
import unicodedata
from urllib.parse import quote

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.accounts.models import Invitation, User
from apps.accounts.services import log_audit_event
from apps.audit.models import AuditEvent
from apps.beneficiaries.models import BeneficiaryAllocation, WillBeneficiary
from apps.documents.storage import private_document_storage
from apps.documents.validation import validate_upload
from apps.wills.models import Will

from .permissions import is_assigned_lawyer, lawyer_case_scope_is_authorized
from .models import (
    CaseEvidence,
    CaseEvidenceReviewHistory,
    CaseStatusHistory,
    CaseWitnessConfirmation,
    BeneficiaryNotificationOutbox,
    BeneficiaryRelease,
    EligibilityAssessment,
    VerificationCase,
    VerificationStatusNotificationOutbox,
    WitnessConfirmationNotificationOutbox,
    WillDisclosureAuthorization,
)

# Permitted state transitions map: source_status -> set of allowed target_statuses
PERMITTED_TRANSITIONS = {
    VerificationCase.Status.PENDING_ELIGIBILITY: {
        VerificationCase.Status.OPEN,
        VerificationCase.Status.INFORMATION_REQUIRED,
        VerificationCase.Status.REJECTED,
        VerificationCase.Status.WITHDRAWN,
    },
    VerificationCase.Status.OPEN: {
        VerificationCase.Status.INFORMATION_REQUIRED,
        VerificationCase.Status.UNDER_REVIEW,
        VerificationCase.Status.WITHDRAWN,
    },
    VerificationCase.Status.INFORMATION_REQUIRED: {
        VerificationCase.Status.OPEN,
        VerificationCase.Status.PENDING_ELIGIBILITY,
        VerificationCase.Status.WITHDRAWN,
    },
    VerificationCase.Status.UNDER_REVIEW: {
        VerificationCase.Status.INFORMATION_REQUIRED,
        VerificationCase.Status.APPROVED,
        VerificationCase.Status.REJECTED,
        VerificationCase.Status.WITHDRAWN,
    },
    VerificationCase.Status.APPROVED: set(),
    VerificationCase.Status.REJECTED: set(),
    VerificationCase.Status.WITHDRAWN: set(),
}


def check_pre_death_eligibility(user, will):
    """
    Validates applicant eligibility for a pre-death legal review:
      - Initiator must be the will owner.
      - Will must be in FINALIZED status.
      - No active (non-terminal) pre-death review case can already exist for this will.
    """
    if will is None:
        raise ValidationError({'will': 'A finalized will must be specified for pre-death review.'})

    if will.owner != user:
        raise PermissionDenied('Only the will owner can initiate a pre-death review.')

    if will.status != Will.Status.FINALIZED:
        raise ValidationError({'will': 'Only finalized wills can be submitted for pre-death review.'})

    has_active_case = VerificationCase.objects.filter(
        will=will,
        case_type=VerificationCase.CaseType.PRE_DEATH_REVIEW,
        status__in=VerificationCase.ACTIVE_STATUSES,
    ).exists()
    if has_active_case:
        raise ValidationError({'will': 'An active pre-death review case already exists for this will.'})


def check_post_death_eligibility(user, will):
    """
    Validates applicant eligibility for a post-death beneficiary claim:
      - Initiator must have an active beneficiary relationship on the will.
      - Will must be in FINALIZED status.
    """
    if will is None:
        raise ValidationError({'will': 'A finalized will must be specified for a beneficiary claim.'})

    if will.status != Will.Status.FINALIZED:
        raise ValidationError({'will': 'Only finalized wills can be subject to post-death verification.'})

    # Beneficiary relationship must be ACTIVE
    is_active_beneficiary = WillBeneficiary.objects.filter(
        will=will,
        beneficiary_user=user,
        status=WillBeneficiary.Status.ACTIVE,
    ).exists()

    if not is_active_beneficiary:
        raise PermissionDenied('User is not an active beneficiary for this will.')


def check_executor_claim_eligibility(user, will, claimed_executor_basis=''):
    """
    Validates applicant eligibility for a CLAIMED_EXECUTOR post-death claim:
      - Will must be in FINALIZED status if a will is specified.
      - Basis must not exceed 512 characters.
    """
    if will is not None and will.status != Will.Status.FINALIZED:
        raise ValidationError({'will': 'Only finalized wills can be subject to post-death verification.'})

    if len(claimed_executor_basis) > 512:
        raise ValidationError({'claimed_executor_basis': 'Executor basis must not exceed 512 characters.'})


@transaction.atomic
def transition_case_status(case, target_status, actor, notes='', request=None, audit_event_type=None):
    """
    Internal helper to transition case status, append to CaseStatusHistory,
    and log an audit event.
    """
    allowed_targets = PERMITTED_TRANSITIONS.get(case.status, set())
    if target_status not in allowed_targets:
        raise ValidationError(f'Invalid status transition from {case.status} to {target_status}.')

    old_status = case.status
    case.status = target_status
    if notes:
        if target_status in {VerificationCase.Status.APPROVED, VerificationCase.Status.REJECTED}:
            case.decision_notes = notes
        elif target_status == VerificationCase.Status.INFORMATION_REQUIRED:
            case.information_request_notes = notes

    case.save(update_fields=['status', 'decision_notes', 'information_request_notes', 'updated_at'])

    CaseStatusHistory.objects.create(
        case=case,
        from_status=old_status,
        to_status=target_status,
        actor=actor,
        notes=notes,
    )

    if audit_event_type:
        log_audit_event(
            audit_event_type,
            request=request,
            actor=actor,
            target_user=case.initiator,
            details={
                'case_id': case.pk,
                'from_status': old_status,
                'to_status': target_status,
                'notes': notes,
            },
        )
    enqueue_verification_status_notifications(case)


def enqueue_verification_status_notifications(case):
    if (
        not case.will_id
        or case.will.status != Will.Status.FINALIZED
    ):
        return

    relationships = WillBeneficiary.objects.filter(
        will_id=case.will_id,
        status__in=[WillBeneficiary.Status.PENDING, WillBeneficiary.Status.ACTIVE],
    ).only('pk', 'normalized_email')
    for relationship in relationships:
        notification, created = VerificationStatusNotificationOutbox.objects.get_or_create(
            case=case,
            beneficiary=relationship,
            event_status=case.status,
            defaults={
                'recipient_email': relationship.normalized_email,
                'available_at': timezone.now(),
            },
        )
        if created:
            transaction.on_commit(
                lambda notification_id=notification.pk: dispatch_verification_status_notification(notification_id)
            )


def validate_linked_prior_case(initiator, linked_prior_case):
    """
    Authorizes a `linked_prior_case` reference on a new case.

    The only caller who may link to a prior case is the prior case's own
    initiator. This is the single relationship the case-creation workflow
    supports: a retry or resubmission after rejection is made by the same
    applicant who filed the original case. It is NOT a universal reference
    field, and it must not be used to expose or attach another user's case.

    Anti-enumeration: callers receive a generic 400 (not 404) so that
    unauthorized users cannot probe for another user's case identifiers.
    """
    if linked_prior_case is None:
        return
    if linked_prior_case.initiator_id != initiator.pk:
        raise ValidationError(
            'The referenced prior case is not accessible from this account.'
        )


def create_case(initiator, will, case_type, submission_type, claimed_executor_basis='', linked_prior_case=None, request=None):
    """
    Creates a new VerificationCase within an atomic transaction, using select_for_update
    to prevent duplicate active cases per will per case_type (OD-4).
    """
    # Authorize the linked prior-case reference before any state is mutated.
    validate_linked_prior_case(initiator, linked_prior_case)

    with transaction.atomic():
        if will:
            # Concurrency safeguard: lock any existing active cases for this will and case_type
            active_conflicts = (
                VerificationCase.objects.select_for_update()
                .filter(
                    will=will,
                    case_type=case_type,
                    status__in=VerificationCase.ACTIVE_STATUSES,
                )
                .exists()
            )
            if active_conflicts:
                raise ValidationError('An active case of this type already exists for this will.')
            if (
                case_type == VerificationCase.CaseType.POST_DEATH_VERIFY
                and VerificationCase.objects.select_for_update().filter(
                    will=will,
                    case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
                    status=VerificationCase.Status.APPROVED,
                ).exists()
            ):
                raise ValidationError(
                    'This will has already been approved through post-death verification.'
                )

        # Run eligibility checks based on submission type
        if submission_type == VerificationCase.SubmissionType.OWNER_INITIATED:
            if case_type != VerificationCase.CaseType.PRE_DEATH_REVIEW:
                raise ValidationError({'case_type': 'Owner-initiated cases must be PRE_DEATH_REVIEW.'})
            check_pre_death_eligibility(initiator, will)
            initial_status = VerificationCase.Status.OPEN

        elif submission_type == VerificationCase.SubmissionType.BENEFICIARY_CLAIM:
            if case_type != VerificationCase.CaseType.POST_DEATH_VERIFY:
                raise ValidationError({'case_type': 'Beneficiary claims must be POST_DEATH_VERIFY.'})
            check_post_death_eligibility(initiator, will)
            initial_status = VerificationCase.Status.OPEN

        elif submission_type == VerificationCase.SubmissionType.CLAIMED_EXECUTOR:
            if case_type != VerificationCase.CaseType.POST_DEATH_VERIFY:
                raise ValidationError({'case_type': 'Claimed executor cases must be POST_DEATH_VERIFY.'})
            check_executor_claim_eligibility(initiator, will, claimed_executor_basis)
            # Enters PENDING_ELIGIBILITY state
            initial_status = VerificationCase.Status.PENDING_ELIGIBILITY
        elif submission_type == VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED:
            if case_type != VerificationCase.CaseType.POST_DEATH_VERIFY:
                raise ValidationError({'case_type': 'Legal verifier cases must be POST_DEATH_VERIFY.'})
            if will is None or will.status != Will.Status.FINALIZED:
                raise ValidationError({'will': 'A finalized will is required for post-death verification.'})
            if not Invitation.objects.filter(
                will=will,
                accepted_user=initiator,
                role=Invitation.RoleChoices.LAWYER_VERIFIER,
                status=Invitation.Status.ACCEPTED,
            ).exists():
                raise PermissionDenied('Only a lawyer invited and accepted for this will can initiate verification.')
            initial_status = VerificationCase.Status.OPEN
        else:
            raise ValidationError({'submission_type': 'Invalid submission type.'})

        assigned_lawyer = (
            initiator
            if submission_type == VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED
            else None
        )
        case = VerificationCase.objects.create(
            will=will,
            initiator=initiator,
            assigned_lawyer=assigned_lawyer,
            assigned_at=timezone.now() if assigned_lawyer else None,
            case_type=case_type,
            submission_type=submission_type,
            status=initial_status,
            claimed_executor_basis=claimed_executor_basis,
            linked_prior_case=linked_prior_case,
        )

        CaseStatusHistory.objects.create(
            case=case,
            from_status='',
            to_status=initial_status,
            actor=initiator,
            notes=(
                'Post-death verification started by the assigned legal verifier.'
                if assigned_lawyer
                else 'Case created.'
            ),
        )
        enqueue_verification_status_notifications(case)

        log_audit_event(
            AuditEvent.EventType.VERIFICATION_CASE_CREATED,
            request=request,
            actor=initiator,
            target_user=initiator,
            details={
                'case_id': case.pk,
                'case_type': case_type,
                'submission_type': submission_type,
                'status': initial_status,
            },
        )

        return case


@transaction.atomic
def submit_case(case, actor, request=None):
    """
    Validates minimum evidence and submits a case:
    - Pre-death review: >= 1 evidence file
    - Beneficiary claim: >= 1 file (DEATH_CERTIFICATE or IDENTITY_DOCUMENT)
    - Claimed executor: >= 1 file (IDENTITY_DOCUMENT or PROBATE_DOCUMENT)
    """
    if case.initiator != actor:
        raise PermissionDenied('Only the case initiator can submit the case.')

    allowed_submission_statuses = {VerificationCase.Status.OPEN}
    if case.submission_type == VerificationCase.SubmissionType.CLAIMED_EXECUTOR:
        allowed_submission_statuses.add(VerificationCase.Status.PENDING_ELIGIBILITY)
    if case.status not in allowed_submission_statuses:
        raise ValidationError('This case is not ready for evidence submission.')
    if case.submitted_at:
        return case

    evidence_count = validate_case_submission_evidence(case)
    case.submitted_at = timezone.now()
    case.save(update_fields=['submitted_at', 'updated_at'])
    CaseStatusHistory.objects.create(
        case=case,
        from_status=case.status,
        to_status=case.status,
        actor=actor,
        notes='Required evidence submitted for legal review.',
    )
    log_audit_event(
        AuditEvent.EventType.VERIFICATION_CASE_SUBMITTED,
        request=request,
        actor=actor,
        target_user=case.initiator,
        details={'case_id': case.pk, 'evidence_count': evidence_count},
    )
    return case


def validate_case_submission_evidence(case):
    evidence_qs = case.evidence.all()
    evidence_count = evidence_qs.count()
    if evidence_count < 1:
        raise ValidationError('At least one evidence file is required before submission.')

    evidence_types = set(evidence_qs.values_list('evidence_type', flat=True))

    if case.submission_type == VerificationCase.SubmissionType.BENEFICIARY_CLAIM:
        required_types = {
            CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
            CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
        }
        if not (evidence_types & required_types):
            raise ValidationError(
                'Beneficiary claim requires at least one death certificate or identity document.'
            )
    elif case.submission_type == VerificationCase.SubmissionType.CLAIMED_EXECUTOR:
        required_types = {
            CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
            CaseEvidence.EvidenceType.PROBATE_DOCUMENT,
        }
        if not (evidence_types & required_types):
            raise ValidationError(
                'Claimed executor submission requires at least one identity document or probate document.'
            )
    elif case.submission_type == VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED:
        if CaseEvidence.EvidenceType.DEATH_CERTIFICATE not in evidence_types:
            raise ValidationError('Legal verifier submission requires a death certificate.')
    return evidence_count


def assign_lawyer(case, lawyer, actor, request=None):
    """
    Assigns an authorized lawyer to the case (admin only).
    """
    if actor.role != User.Role.ADMINISTRATOR:
        raise PermissionDenied('Only administrators can assign lawyers to verification cases.')

    if lawyer.role != User.Role.LAWYER_VERIFIER:
        raise ValidationError({'lawyer_id': 'Assigned user must have LAWYER_VERIFIER role.'})

    if not lawyer.is_active:
        raise ValidationError({'lawyer_id': 'Assigned lawyer account must be active.'})

    case.assigned_lawyer = lawyer
    case.assigned_at = timezone.now()
    case.save(update_fields=['assigned_lawyer', 'assigned_at', 'updated_at'])

    CaseStatusHistory.objects.create(
        case=case,
        from_status=case.status,
        to_status=case.status,
        actor=actor,
        notes=f'Assigned lawyer: {lawyer.first_name} {lawyer.last_name}'.strip(),
    )

    log_audit_event(
        AuditEvent.EventType.VERIFICATION_CASE_ASSIGNED,
        request=request,
        actor=actor,
        target_user=lawyer,
        details={'case_id': case.pk, 'lawyer_id': lawyer.pk},
    )
    return case


def assign_invited_lawyer(case, invitation, actor, request=None):
    if case.initiator_id != actor.pk or case.will_id is None or case.will.owner_id != actor.pk:
        raise PermissionDenied('Only the will owner who initiated this case can assign an invited reviewer.')
    if (
        invitation.inviter_id != actor.pk
        or invitation.will_id != case.will_id
        or invitation.role != Invitation.RoleChoices.LAWYER_VERIFIER
        or invitation.status != Invitation.Status.ACCEPTED
        or invitation.accepted_user_id is None
    ):
        raise ValidationError({'invitation_id': 'Choose an accepted legal verifier invitation for this will.'})
    lawyer = invitation.accepted_user
    if lawyer.account_status != User.AccountStatus.ACTIVE or not lawyer.email_verified:
        raise ValidationError({'invitation_id': 'The invited lawyer account must be active and email-verified.'})
    if case.status not in {
        VerificationCase.Status.OPEN,
        VerificationCase.Status.INFORMATION_REQUIRED,
        VerificationCase.Status.UNDER_REVIEW,
        VerificationCase.Status.APPROVED,
    }:
        raise ValidationError('A legal verifier can be assigned only to an active or approved case.')
    if case.assigned_lawyer_id not in (None, lawyer.pk):
        raise ValidationError('A different legal verifier is already assigned to this case.')

    case.assigned_lawyer = lawyer
    case.assigned_at = timezone.now()
    case.save(update_fields=['assigned_lawyer', 'assigned_at', 'updated_at'])
    CaseStatusHistory.objects.create(
        case=case,
        from_status=case.status,
        to_status=case.status,
        actor=actor,
        notes=f'Will owner assigned invited legal verifier: {lawyer.first_name} {lawyer.last_name}'.strip(),
    )
    log_audit_event(
        AuditEvent.EventType.VERIFICATION_CASE_ASSIGNED,
        request=request,
        actor=actor,
        target_user=lawyer,
        details={'case_id': case.pk, 'lawyer_id': lawyer.pk, 'invitation_id': invitation.pk, 'assignment_source': 'owner_invitation'},
    )
    return case


def assess_eligibility(case, lawyer, is_eligible, notes='', request=None):
    """
    Lawyer reviews executor authority claim for a CLAIMED_EXECUTOR case in PENDING_ELIGIBILITY.
    If is_eligible=True, transitions to OPEN.
    If is_eligible=False, transitions to REJECTED.
    """
    if case.assigned_lawyer != lawyer:
        raise PermissionDenied('Only the assigned lawyer can assess eligibility.')

    if case.status != VerificationCase.Status.PENDING_ELIGIBILITY:
        raise ValidationError('Eligibility can only be assessed while case is in PENDING_ELIGIBILITY.')
    if case.submitted_at is None:
        raise ValidationError('The claimed executor must submit the required evidence before eligibility assessment.')

    assessment, _ = EligibilityAssessment.objects.update_or_create(
        case=case,
        defaults={
            'assessed_by': lawyer,
            'is_eligible': is_eligible,
            'notes': notes,
        },
    )

    target_status = VerificationCase.Status.OPEN if is_eligible else VerificationCase.Status.REJECTED
    transition_case_status(
        case,
        target_status,
        actor=lawyer,
        notes=notes,
        request=request,
        audit_event_type=AuditEvent.EventType.VERIFICATION_ELIGIBILITY_CHECKED,
    )
    return assessment


def begin_review(case, actor, request=None):
    """
    Transitions OPEN -> UNDER_REVIEW (assigned lawyer only).
    """
    if case.assigned_lawyer != actor:
        raise PermissionDenied('Only the assigned lawyer can begin review.')
    if (
        case.case_type == VerificationCase.CaseType.POST_DEATH_VERIFY
        and case.submitted_at is None
    ):
        raise ValidationError('The death report and required supporting evidence must be submitted before legal review can begin.')

    transition_case_status(
        case,
        VerificationCase.Status.UNDER_REVIEW,
        actor=actor,
        notes='Review commenced.',
        request=request,
        audit_event_type=AuditEvent.EventType.VERIFICATION_REVIEW_BEGUN,
    )
    return case


def request_information(case, actor, notes, request=None):
    """
    Transitions OPEN or UNDER_REVIEW or PENDING_ELIGIBILITY -> INFORMATION_REQUIRED.
    """
    if case.assigned_lawyer != actor:
        raise PermissionDenied('Only the assigned lawyer can request additional information.')

    if not notes.strip():
        raise ValidationError({'notes': 'Notes explaining the requested information are required.'})
    if (
        case.case_type == VerificationCase.CaseType.POST_DEATH_VERIFY
        and case.submitted_at is None
    ):
        raise ValidationError('The death report and required supporting evidence must be submitted before legal review can request more information.')

    transition_case_status(
        case,
        VerificationCase.Status.INFORMATION_REQUIRED,
        actor=actor,
        notes=notes,
        request=request,
        audit_event_type=AuditEvent.EventType.VERIFICATION_INFORMATION_REQUESTED,
    )
    return case


@transaction.atomic
def submit_additional_information(case, actor, request=None):
    """
    Transitions INFORMATION_REQUIRED -> OPEN (or PENDING_ELIGIBILITY for claimed executor).
    Requires case initiator.
    """
    if case.initiator != actor:
        raise PermissionDenied('Only the case initiator can resubmit information.')

    if case.status != VerificationCase.Status.INFORMATION_REQUIRED:
        raise ValidationError('Case is not currently awaiting additional information.')

    evidence_count = validate_case_submission_evidence(case)
    case.submitted_at = timezone.now()
    case.save(update_fields=['submitted_at', 'updated_at'])
    target_status = (
        VerificationCase.Status.PENDING_ELIGIBILITY
        if case.submission_type == VerificationCase.SubmissionType.CLAIMED_EXECUTOR
        and not hasattr(case, 'eligibility_assessment')
        else VerificationCase.Status.OPEN
    )

    transition_case_status(
        case,
        target_status,
        actor=actor,
        notes='Additional information provided by claimant.',
        request=request,
        audit_event_type=AuditEvent.EventType.VERIFICATION_CASE_RESUBMITTED,
    )
    log_audit_event(
        AuditEvent.EventType.VERIFICATION_CASE_SUBMITTED,
        request=request,
        actor=actor,
        target_user=case.initiator,
        details={'case_id': case.pk, 'evidence_count': evidence_count, 'resubmission': True},
    )
    return case


@transaction.atomic
@transaction.atomic
def record_decision(case, actor, decision, notes='', request=None):
    """
    Records APPROVED or REJECTED decision (assigned lawyer only).
    """
    case = VerificationCase.objects.select_for_update().get(pk=case.pk)
    if case.assigned_lawyer != actor:
        raise PermissionDenied('Only the assigned lawyer can record a decision.')

    if decision not in {VerificationCase.Status.APPROVED, VerificationCase.Status.REJECTED}:
        raise ValidationError({'decision': 'Decision must be APPROVED or REJECTED.'})
    if not notes.strip():
        raise ValidationError({'notes': 'Supporting findings are required for a final decision.'})
    if (
        decision == VerificationCase.Status.APPROVED
        and case.case_type == VerificationCase.CaseType.POST_DEATH_VERIFY
    ):
        validate_post_death_evidence_review(case)

    transition_case_status(
        case,
        decision,
        actor=actor,
        notes=notes,
        request=request,
        audit_event_type=AuditEvent.EventType.VERIFICATION_DECISION_RECORDED,
    )
    if decision == VerificationCase.Status.APPROVED and case.case_type == VerificationCase.CaseType.POST_DEATH_VERIFY:
        request_case_witness_confirmations(case)
    return case


def validate_post_death_evidence_review(case):
    evidence = list(case.evidence.all())
    if not evidence:
        raise ValidationError('Supporting evidence must be uploaded and reviewed before approval.')
    unresolved = [
        item for item in evidence
        if item.review_status in {
            CaseEvidence.ReviewStatus.PENDING,
            CaseEvidence.ReviewStatus.ADDITIONAL_INFORMATION_REQUIRED,
        }
    ]
    if unresolved:
        raise ValidationError('Every submitted evidence item must be reviewed before approval.')

    accepted_types = {
        item.evidence_type
        for item in evidence
        if item.review_status == CaseEvidence.ReviewStatus.ACCEPTED
    }
    if case.submission_type == VerificationCase.SubmissionType.BENEFICIARY_CLAIM:
        required_types = {
            CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
            CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
        }
    elif case.submission_type == VerificationCase.SubmissionType.CLAIMED_EXECUTOR:
        required_types = {
            CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
            CaseEvidence.EvidenceType.PROBATE_DOCUMENT,
        }
    elif case.submission_type == VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED:
        required_types = {CaseEvidence.EvidenceType.DEATH_CERTIFICATE}
    else:
        required_types = set()
    if required_types and not (accepted_types & required_types):
        raise ValidationError('At least one required post-death evidence type must be accepted before approval.')


def withdraw_case(case, actor, request=None):
    """
    Transitions non-terminal case to WITHDRAWN (initiator or admin only).
    """
    if actor != case.initiator and actor.role != User.Role.ADMINISTRATOR:
        raise PermissionDenied('Only the case initiator or an administrator can withdraw the case.')

    if case.status in VerificationCase.TERMINAL_STATUSES:
        raise ValidationError('Terminal cases cannot be withdrawn.')

    transition_case_status(
        case,
        VerificationCase.Status.WITHDRAWN,
        actor=actor,
        notes='Case withdrawn.',
        request=request,
        audit_event_type=AuditEvent.EventType.VERIFICATION_CASE_WITHDRAWN,
    )
    return case


def upload_evidence(case, actor, upload_file, evidence_type, description='', request=None):
    """
    Validates uploaded file via validate_upload, stores in private_document_storage,
    creates CaseEvidence, and logs audit event.
    sufficiency_flag is default False and NEVER set here.
    """
    is_case_lawyer = is_assigned_lawyer(case, actor)
    if case.initiator != actor and not is_case_lawyer:
        raise PermissionDenied('Only the case initiator or assigned lawyer can upload evidence.')
    if is_case_lawyer and not lawyer_case_scope_is_authorized(case, actor):
        raise PermissionDenied('This case is not currently authorized for lawyer evidence access.')

    if case.status in VerificationCase.TERMINAL_STATUSES:
        raise ValidationError('Cannot upload evidence to a case in a terminal status.')

    if evidence_type not in CaseEvidence.EvidenceType.values:
        raise ValidationError({'evidence_type': 'Invalid evidence type.'})

    validated = validate_upload(upload_file)
    storage_key = private_document_storage.save(validated)

    evidence = CaseEvidence.objects.create(
        case=case,
        uploaded_by=actor,
        evidence_type=evidence_type,
        description=description,
        original_filename=validated.filename,
        storage_key=storage_key,
        media_type=validated.media_type,
        file_size=validated.file_size,
        checksum_sha256=validated.checksum_sha256,
        sufficiency_flag=False,
    )

    log_audit_event(
        AuditEvent.EventType.VERIFICATION_EVIDENCE_UPLOADED,
        request=request,
        actor=actor,
        target_user=case.initiator,
        details={
            'case_id': case.pk,
            'evidence_id': evidence.pk,
            'evidence_type': evidence_type,
        },
    )

    if (
        evidence_type == CaseEvidence.EvidenceType.DEATH_CERTIFICATE
        and case.case_type == VerificationCase.CaseType.POST_DEATH_VERIFY
    ):
        from apps.ai_services.services import enqueue_death_certificate_ocr
        enqueue_death_certificate_ocr(evidence, actor=actor, request=request)

    return evidence


def set_evidence_sufficiency(evidence, actor, sufficiency_flag, request=None):
    """
    Allows the assigned lawyer to set or clear the sufficiency_flag.

    Emits VERIFICATION_EVIDENCE_SUFFICIENCY_CHANGED only when the flag actually
    changes; repeated calls with the same value are idempotent and produce no
    audit event (avoids misleading audit history).
    """
    if evidence.case.assigned_lawyer != actor:
        raise PermissionDenied('Only the assigned lawyer can set evidence sufficiency.')

    new_flag = bool(sufficiency_flag)
    old_flag = bool(evidence.sufficiency_flag)

    if old_flag == new_flag:
        return evidence

    evidence.sufficiency_flag = new_flag
    evidence.save(update_fields=['sufficiency_flag'])

    log_audit_event(
        AuditEvent.EventType.VERIFICATION_EVIDENCE_SUFFICIENCY_CHANGED,
        request=request,
        actor=actor,
        target_user=evidence.case.initiator,
        details={
            'case_id': evidence.case_id,
            'evidence_id': evidence.pk,
            'old_sufficiency': old_flag,
            'new_sufficiency': new_flag,
        },
    )
    return evidence


@transaction.atomic
def review_case_evidence(evidence, actor, review_status, reason='', request=None):
    if not is_assigned_lawyer(evidence.case, actor):
        raise PermissionDenied('Only the assigned lawyer can review case evidence.')
    if evidence.case.status != VerificationCase.Status.UNDER_REVIEW:
        raise ValidationError('Evidence can be reviewed only while the case is under legal review.')
    if review_status not in CaseEvidence.ReviewStatus.values:
        raise ValidationError({'review_status': 'Choose a valid evidence review status.'})
    if (
        review_status in {
            CaseEvidence.ReviewStatus.REJECTED,
            CaseEvidence.ReviewStatus.ADDITIONAL_INFORMATION_REQUIRED,
        }
        and not reason.strip()
    ):
        raise ValidationError({'reason': 'A reason is required when rejecting evidence or requesting more information.'})

    previous_status = evidence.review_status
    evidence.review_status = review_status
    evidence.review_reason = reason.strip()
    evidence.reviewed_by = actor
    evidence.reviewed_at = timezone.now()
    evidence.sufficiency_flag = review_status == CaseEvidence.ReviewStatus.ACCEPTED
    evidence.save(update_fields=[
        'review_status',
        'review_reason',
        'reviewed_by',
        'reviewed_at',
        'sufficiency_flag',
    ])
    CaseEvidenceReviewHistory.objects.create(
        evidence=evidence,
        previous_status=previous_status,
        review_status=review_status,
        reason=evidence.review_reason,
        actor=actor,
    )
    log_audit_event(
        AuditEvent.EventType.VERIFICATION_EVIDENCE_REVIEWED,
        request=request,
        actor=actor,
        target_user=evidence.case.initiator,
        details={
            'case_id': evidence.case_id,
            'evidence_id': evidence.pk,
            'previous_review_status': previous_status,
            'review_status': review_status,
            'reason': evidence.review_reason,
        },
    )
    return evidence


def authorize_will_disclosure(case, actor, upload_file, request=None):
    """
    Authorizes a will copy disclosure for pre-death review:
      - actor must be will owner.
      - case_type must be PRE_DEATH_REVIEW.
      - creates or replaces WillDisclosureAuthorization with a dedicated copy in private storage.
      - logs BOTH VERIFICATION_EVIDENCE_UPLOADED and WILL_DISCLOSURE_AUTHORIZED audit events.
    """
    if case.case_type != VerificationCase.CaseType.PRE_DEATH_REVIEW:
        raise ValidationError('Will disclosure authorization is only permitted for pre-death review.')

    if case.will is None or case.will.owner != actor:
        raise PermissionDenied('Only the will owner can authorize will disclosure.')

    validated = validate_upload(upload_file)
    storage_key = private_document_storage.save(validated)

    # If previous authorization existed, deactivate and update
    existing = getattr(case, 'disclosure_authorization', None)
    if existing:
        existing.is_active = True
        existing.revoked_at = None
        existing.storage_key = storage_key
        existing.original_filename = validated.filename
        existing.media_type = validated.media_type
        existing.file_size = validated.file_size
        existing.checksum_sha256 = validated.checksum_sha256
        existing.save()
        auth = existing
    else:
        auth = WillDisclosureAuthorization.objects.create(
            case=case,
            authorised_by=actor,
            storage_key=storage_key,
            original_filename=validated.filename,
            media_type=validated.media_type,
            file_size=validated.file_size,
            checksum_sha256=validated.checksum_sha256,
            is_active=True,
        )

    # Distinct audit events
    log_audit_event(
        AuditEvent.EventType.VERIFICATION_EVIDENCE_UPLOADED,
        request=request,
        actor=actor,
        target_user=actor,
        details={'case_id': case.pk, 'disclosure_auth_id': auth.pk},
    )
    log_audit_event(
        AuditEvent.EventType.WILL_DISCLOSURE_AUTHORIZED,
        request=request,
        actor=actor,
        target_user=actor,
        details={'case_id': case.pk, 'disclosure_auth_id': auth.pk},
    )

    return auth


def revoke_will_disclosure(case, actor, request=None):
    """
    Revokes the active will copy disclosure (will owner only).
    """
    if case.will is None or case.will.owner != actor:
        raise PermissionDenied('Only the will owner can revoke will disclosure.')

    auth = getattr(case, 'disclosure_authorization', None)
    if not auth or not auth.is_active:
        raise ValidationError('No active will disclosure exists for this case.')

    auth.is_active = False
    auth.revoked_at = timezone.now()
    auth.save(update_fields=['is_active', 'revoked_at'])

    log_audit_event(
        AuditEvent.EventType.WILL_DISCLOSURE_REVOKED,
        request=request,
        actor=actor,
        target_user=actor,
        details={'case_id': case.pk, 'disclosure_auth_id': auth.pk},
    )
    return auth


@transaction.atomic
def review_beneficiary_allocation(case, allocation, actor, review_status, request=None):
    if not is_assigned_lawyer(case, actor):
        raise PermissionDenied('Only the assigned lawyer can review allocations for this case.')
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status not in {
            VerificationCase.Status.UNDER_REVIEW,
            VerificationCase.Status.APPROVED,
        }
    ):
        raise ValidationError('Allocation review requires an active or approved post-death verification case.')
    if allocation.beneficiary.will_id != case.will_id:
        raise PermissionDenied('Allocation is not part of this verification case.')
    if review_status not in {
        BeneficiaryAllocation.ReviewStatus.VERIFIED,
        BeneficiaryAllocation.ReviewStatus.WITHHELD,
    }:
        raise ValidationError({'review_status': 'Review status must be VERIFIED or WITHHELD.'})
    if hasattr(allocation, 'release_authorization'):
        raise ValidationError('An allocation cannot be changed after release authorization.')

    allocation.review_status = review_status
    allocation.reviewed_by = actor
    allocation.reviewed_case = case
    allocation.reviewed_at = timezone.now()
    allocation.save(update_fields=['review_status', 'reviewed_by', 'reviewed_case', 'reviewed_at', 'updated_at'])
    log_audit_event(
        AuditEvent.EventType.BENEFICIARY_ALLOCATION_REVIEWED,
        request=request,
        actor=actor,
        target_user=case.initiator,
        details={
            'case_id': case.pk,
            'allocation_id': allocation.pk,
            'relationship_id': allocation.beneficiary_id,
            'review_status': review_status,
        },
    )
    return allocation


def get_case_beneficiary_allocations(case, actor):
    if actor.role != User.Role.ADMINISTRATOR and not is_assigned_lawyer(case, actor):
        raise PermissionDenied('Only the assigned lawyer or an administrator can view allocations for this case.')
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status not in {
            VerificationCase.Status.UNDER_REVIEW,
            VerificationCase.Status.APPROVED,
        }
    ):
        raise ValidationError('Allocations are available only during an active or approved post-death verification case.')
    return BeneficiaryAllocation.objects.filter(
        beneficiary__will_id=case.will_id,
        beneficiary__relationship_type__in=[
            WillBeneficiary.RelationshipType.PRIMARY,
            WillBeneficiary.RelationshipType.CONTINGENT,
            WillBeneficiary.RelationshipType.RESIDUAL,
        ],
        beneficiary__status__in=[WillBeneficiary.Status.PENDING, WillBeneficiary.Status.ACTIVE],
    ).select_related('beneficiary').order_by('pk')


@transaction.atomic
def request_case_witness_confirmations(case):
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status != VerificationCase.Status.APPROVED
        or case.will_id is None
    ):
        return []

    from apps.workflow.models import CaseWorkflow

    workflow_case, _ = CaseWorkflow.objects.select_for_update().get_or_create(case=case)
    if workflow_case.witness_set_frozen_at:
        return list(
            CaseWitnessConfirmation.objects.filter(case=case)
            .select_related('witness', 'invitation')
            .order_by('requested_at', 'pk')
        )

    invitations = Invitation.objects.filter(
        will_id=case.will_id,
        role=Invitation.RoleChoices.WITNESS,
        status=Invitation.Status.ACCEPTED,
        accepted_user__isnull=False,
        accepted_user__account_status=User.AccountStatus.ACTIVE,
        accepted_user__email_verified=True,
    ).select_related('accepted_user')
    confirmations = []
    for invitation in invitations:
        confirmation, created = CaseWitnessConfirmation.objects.get_or_create(
            case=case,
            invitation=invitation,
            defaults={'witness': invitation.accepted_user},
        )
        if created:
            log_audit_event(
                AuditEvent.EventType.SECURITY_ALERT,
                actor=case.assigned_lawyer,
                target_user=invitation.accepted_user,
                details={
                    'event': 'post_death_witness_confirmation_requested',
                    'case_id': case.pk,
                    'confirmation_id': confirmation.pk,
                    'invitation_id': invitation.pk,
                },
            )
        outbox, created = WitnessConfirmationNotificationOutbox.objects.get_or_create(
            confirmation=confirmation,
            defaults={
                'recipient_email': invitation.email,
                'available_at': timezone.now(),
            },
        )
        if created:
            transaction.on_commit(
                lambda outbox_id=outbox.pk: dispatch_witness_confirmation_notification(outbox_id)
            )
        confirmations.append(confirmation)
    workflow_case.witness_set_frozen_at = timezone.now()
    workflow_case.witness_count = len(confirmations)
    workflow_case.save(update_fields=['witness_set_frozen_at', 'witness_count', 'updated_at'])
    return confirmations


def _normalized_beneficiary_name(value):
    if not isinstance(value, str):
        return ''
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def _will_entry_name(entry, key):
    if isinstance(entry, str) and key == 'full_name':
        return entry
    if isinstance(entry, dict):
        value = entry.get(key)
        return value if isinstance(value, str) else ''
    return ''


def get_beneficiary_will_entries(relationship):
    """Return only exact-name entries from the will, never the full will content."""
    content = relationship.will.content if isinstance(relationship.will.content, dict) else {}
    beneficiary_name = _normalized_beneficiary_name(relationship.full_name)
    if not beneficiary_name:
        return {
            'eligible': False,
            'reason': 'Add the beneficiary full name to the will and beneficiary record before review.',
            'beneficiary_entries': [],
            'gifts': [],
        }

    sibling_relationships = WillBeneficiary.objects.filter(
        will_id=relationship.will_id,
        status__in=[WillBeneficiary.Status.PENDING, WillBeneficiary.Status.ACTIVE],
        relationship_type__in=[
            WillBeneficiary.RelationshipType.PRIMARY,
            WillBeneficiary.RelationshipType.CONTINGENT,
            WillBeneficiary.RelationshipType.RESIDUAL,
        ],
    ).only('id', 'full_name')
    duplicate_name = sum(
        _normalized_beneficiary_name(item.full_name) == beneficiary_name
        for item in sibling_relationships
    ) > 1

    beneficiary_entries = []
    for entry in content.get('beneficiaries', []) if isinstance(content.get('beneficiaries'), list) else []:
        if _normalized_beneficiary_name(_will_entry_name(entry, 'full_name')) != beneficiary_name:
            continue
        if isinstance(entry, dict):
            beneficiary_entries.append({
                key: entry[key]
                for key in ('full_name', 'relationship', 'notes')
                if isinstance(entry.get(key), str) and entry[key].strip()
            })
        else:
            beneficiary_entries.append({'full_name': entry.strip()})

    gifts = []
    for gift in content.get('gifts', []) if isinstance(content.get('gifts'), list) else []:
        if not isinstance(gift, dict):
            continue
        if _normalized_beneficiary_name(_will_entry_name(gift, 'beneficiary_name')) != beneficiary_name:
            continue
        gifts.append({
            key: gift[key]
            for key in ('beneficiary_name', 'description', 'conditions')
            if isinstance(gift.get(key), str) and gift[key].strip()
        })

    reason = ''
    if duplicate_name:
        reason = 'More than one active beneficiary relationship has this name; the will entry cannot be assigned safely.'
    elif not gifts:
        reason = 'No specific gift in the will exactly matches this beneficiary name.'
    return {
        'eligible': not duplicate_name and bool(gifts),
        'reason': reason,
        'beneficiary_entries': beneficiary_entries,
        'gifts': gifts,
    }


def get_case_beneficiary_will_entries(case, actor):
    if not is_assigned_lawyer(case, actor):
        raise PermissionDenied('Only the assigned lawyer can review beneficiary entries for this case.')
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status not in {VerificationCase.Status.UNDER_REVIEW, VerificationCase.Status.APPROVED}
        or case.will_id is None
    ):
        raise ValidationError('Beneficiary will entries are available only during an active or approved post-death verification case.')

    relationships = WillBeneficiary.objects.filter(
        will_id=case.will_id,
        relationship_type__in=[
            WillBeneficiary.RelationshipType.PRIMARY,
            WillBeneficiary.RelationshipType.CONTINGENT,
            WillBeneficiary.RelationshipType.RESIDUAL,
        ],
        status__in=[WillBeneficiary.Status.PENDING, WillBeneficiary.Status.ACTIVE],
    ).select_related(
        'will_entry_reviewed_by',
        'will_entry_reviewed_case',
        'beneficiary_user',
    ).order_by('pk')

    releases = {
        release.beneficiary_id: release
        for release in BeneficiaryRelease.objects.filter(case=case, beneficiary__in=relationships)
        .select_related('notification')
    }
    results = []
    for relationship in relationships:
        entries = get_beneficiary_will_entries(relationship)
        release = releases.get(relationship.pk)
        notification = getattr(release, 'notification', None) if release else None
        results.append({
            'beneficiary_id': relationship.pk,
            'full_name': relationship.full_name,
            'recipient_email': relationship.normalized_email,
            'relationship_type': relationship.relationship_type,
            **entries,
            'review_status': relationship.will_entry_review_status,
            'reviewed_at': relationship.will_entry_reviewed_at,
            'release_id': release.pk if release else None,
            'release_status': release.status if release else None,
            'notification_status': notification.status if notification else None,
        })
    return results


@transaction.atomic
def review_case_beneficiary_will_entry(case, relationship, actor, review_status, request=None):
    if not is_assigned_lawyer(case, actor):
        raise PermissionDenied('Only the assigned lawyer can review beneficiary entries for this case.')
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status not in {VerificationCase.Status.UNDER_REVIEW, VerificationCase.Status.APPROVED}
        or relationship.will_id != case.will_id
        or relationship.relationship_type not in {
            WillBeneficiary.RelationshipType.PRIMARY,
            WillBeneficiary.RelationshipType.CONTINGENT,
            WillBeneficiary.RelationshipType.RESIDUAL,
        }
    ):
        raise ValidationError('Beneficiary review requires a beneficiary relationship on this post-death case.')
    if relationship.status not in {WillBeneficiary.Status.PENDING, WillBeneficiary.Status.ACTIVE}:
        raise ValidationError('Only an active beneficiary relationship can be reviewed.')
    if review_status not in {
        WillBeneficiary.WillEntryReviewStatus.VERIFIED,
        WillBeneficiary.WillEntryReviewStatus.WITHHELD,
    }:
        raise ValidationError({'review_status': 'Review status must be VERIFIED or WITHHELD.'})
    if review_status == WillBeneficiary.WillEntryReviewStatus.VERIFIED:
        entries = get_beneficiary_will_entries(relationship)
        if not entries['eligible']:
            raise ValidationError({'review_status': entries['reason']})
    if hasattr(relationship, 'will_content_release'):
        raise ValidationError('A beneficiary entry cannot be changed after release authorization.')

    relationship.will_entry_review_status = review_status
    relationship.will_entry_reviewed_by = actor
    relationship.will_entry_reviewed_case = case
    relationship.will_entry_reviewed_at = timezone.now()
    relationship.save(update_fields=[
        'will_entry_review_status',
        'will_entry_reviewed_by',
        'will_entry_reviewed_case',
        'will_entry_reviewed_at',
        'updated_at',
    ])
    log_audit_event(
        AuditEvent.EventType.SECURITY_ALERT,
        request=request,
        actor=actor,
        target_user=relationship.beneficiary_user,
        details={
            'event': 'beneficiary_will_entries_reviewed',
            'case_id': case.pk,
            'relationship_id': relationship.pk,
            'review_status': review_status,
        },
    )
    return relationship


def _validate_beneficiary_release_prerequisites(case, actor):
    if (
        not is_assigned_lawyer(case, actor)
        or actor.account_status != User.AccountStatus.ACTIVE
    ):
        raise PermissionDenied('Only the active lawyer assigned to this case can authorize beneficiary releases.')
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status != VerificationCase.Status.APPROVED
        or case.will_id is None
        or case.assigned_lawyer is None
        or not is_assigned_lawyer(case, case.assigned_lawyer)
    ):
        raise ValidationError('Releases require an approved post-death verification case linked to a will.')

    from apps.workflow.models import CaseWorkflow, WorkflowStatus, WitnessWorkflowConfirmation

    frozen_confirmations = CaseWitnessConfirmation.objects.filter(case=case)
    try:
        workflow_case = case.blockchain_workflow
    except CaseWorkflow.DoesNotExist:
        raise ValidationError('The witness list was not frozen when the lawyer approved this case.')
    if not workflow_case.witness_set_frozen_at or workflow_case.witness_count < 1:
        raise ValidationError('At least one witness must be frozen at lawyer approval before inheritance can be released.')
    if frozen_confirmations.count() != workflow_case.witness_count:
        raise ValidationError('The frozen witness list is incomplete; release is blocked.')
    if frozen_confirmations.exclude(status=CaseWitnessConfirmation.Status.CONFIRMED).exists():
        raise ValidationError('Every witness on the frozen list must confirm before inheritance can be released.')
    if workflow_case.status != 'CONFIRMED':
        raise ValidationError('The blockchain case approval must be confirmed before inheritance can be released.')
    if WitnessWorkflowConfirmation.objects.filter(
        confirmation__case=case,
    ).exclude(status=WorkflowStatus.CONFIRMED).exists():
        raise ValidationError('Every witness confirmation must be confirmed on the workflow chain before inheritance can be released.')
    if WitnessWorkflowConfirmation.objects.filter(confirmation__case=case).count() != workflow_case.witness_count:
        raise ValidationError('The on-chain witness confirmation set is incomplete; release is blocked.')


@transaction.atomic
def authorize_beneficiary_will_content_releases(case, beneficiary_ids, actor, request=None):
    raise ValidationError(
        'Database-only beneficiary releases are disabled; use a signed workflow-chain authorization.'
    )


@transaction.atomic
def authorize_beneficiary_releases(case, allocation_ids, actor, request=None):
    _validate_beneficiary_release_prerequisites(case, actor)
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status != VerificationCase.Status.APPROVED
        or case.will_id is None
    ):
        raise ValidationError('Releases require an approved post-death verification case linked to a will.')
    if not allocation_ids or len(allocation_ids) != len(set(allocation_ids)):
        raise ValidationError({'allocation_ids': 'Provide a non-empty list of unique allocation IDs.'})

    allocations = list(
        BeneficiaryAllocation.objects.select_for_update()
        .select_related('beneficiary')
        .filter(pk__in=allocation_ids, beneficiary__will_id=case.will_id)
    )
    if len(allocations) != len(allocation_ids):
        raise ValidationError({'allocation_ids': 'One or more allocations are unavailable for this case.'})

    releases = []
    outbox_ids = []
    for allocation in allocations:
        if allocation.review_status != BeneficiaryAllocation.ReviewStatus.VERIFIED:
            raise ValidationError({'allocation_ids': 'Every released allocation must be reviewed as VERIFIED.'})
        if (
            allocation.reviewed_case_id != case.pk
            or allocation.reviewed_by_id != case.assigned_lawyer_id
            or allocation.reviewed_at is None
        ):
            raise ValidationError({'allocation_ids': 'Every released allocation must have a completed review by the assigned lawyer.'})
        if allocation.beneficiary.status not in (WillBeneficiary.Status.PENDING, WillBeneficiary.Status.ACTIVE):
            raise ValidationError({'allocation_ids': 'Allocations for inactive beneficiary relationships cannot be released.'})

        existing = BeneficiaryRelease.objects.select_for_update().filter(allocation=allocation).first()
        if existing and existing.case_id != case.pk:
            raise ValidationError({'allocation_ids': 'An allocation cannot be released under multiple verification cases.'})
        release, created = BeneficiaryRelease.objects.get_or_create(
            allocation=allocation,
            defaults={
                'case': case,
                'authorized_by': actor,
                'status': BeneficiaryRelease.Status.AUTHORIZED,
            },
        )
        if release.status != BeneficiaryRelease.Status.AUTHORIZED:
            raise ValidationError({'allocation_ids': 'A revoked release cannot be re-authorized through this endpoint.'})
        outbox, _ = BeneficiaryNotificationOutbox.objects.get_or_create(
            release=release,
            defaults={
                'recipient_email': allocation.beneficiary.normalized_email,
                'available_at': timezone.now(),
            },
        )
        if created:
            log_audit_event(
                AuditEvent.EventType.BENEFICIARY_RELEASE_AUTHORIZED,
                request=request,
                actor=actor,
                target_user=allocation.beneficiary.beneficiary_user,
                details={
                    'case_id': case.pk,
                    'release_id': release.pk,
                    'allocation_id': allocation.pk,
                    'relationship_id': allocation.beneficiary_id,
                },
            )
        releases.append(release)
        if outbox.status == BeneficiaryNotificationOutbox.Status.PENDING:
            outbox_ids.append(outbox.pk)

    for outbox_id in outbox_ids:
        transaction.on_commit(lambda notification_id=outbox_id: dispatch_beneficiary_notification(notification_id))
    return releases


def dispatch_witness_confirmation_notification(outbox_id):
    now = timezone.now()
    with transaction.atomic():
        outbox = (
            WitnessConfirmationNotificationOutbox.objects.select_for_update()
            .select_related('confirmation__case', 'confirmation__witness')
            .filter(pk=outbox_id)
            .first()
        )
        if not outbox or outbox.status == WitnessConfirmationNotificationOutbox.Status.DELIVERED:
            return False
        if (
            outbox.status in {
                WitnessConfirmationNotificationOutbox.Status.PENDING,
                WitnessConfirmationNotificationOutbox.Status.FAILED,
            }
            and outbox.available_at > now
        ):
            return False
        if (
            outbox.status == WitnessConfirmationNotificationOutbox.Status.PROCESSING
            and outbox.updated_at > now - timedelta(minutes=10)
        ):
            return False
        if outbox.confirmation.case.status != VerificationCase.Status.APPROVED:
            return False
        outbox.status = WitnessConfirmationNotificationOutbox.Status.PROCESSING
        outbox.attempt_count += 1
        outbox.last_error = ''
        outbox.save(update_fields=['status', 'attempt_count', 'last_error', 'updated_at'])

    confirmation_url = f"{settings.FRONTEND_BASE_URL.rstrip('/')}/dashboard/witness-confirmations"
    try:
        if settings.EMAIL_BACKEND == 'django.core.mail.backends.console.EmailBackend':
            raise RuntimeError('A non-console email backend is required for witness confirmation delivery.')
        accepted = send_mail(
            'WillChain witness confirmation requested',
            'A post-death verification has reached the witness confirmation stage. Sign in to WillChain SL to respond.\n\n'
            f'Open your confirmation requests: {confirmation_url}',
            settings.DEFAULT_FROM_EMAIL,
            [outbox.recipient_email],
            fail_silently=False,
        )
        if accepted != 1:
            raise RuntimeError('Notification provider did not accept the message.')
    except Exception as exc:
        with transaction.atomic():
            failed = WitnessConfirmationNotificationOutbox.objects.select_for_update().get(pk=outbox_id)
            failed.status = WitnessConfirmationNotificationOutbox.Status.FAILED
            failed.last_error = type(exc).__name__[:128]
            failed.available_at = timezone.now() + timedelta(minutes=min(2 ** min(failed.attempt_count, 10), 1440))
            failed.save(update_fields=['status', 'last_error', 'available_at', 'updated_at'])
        return False

    with transaction.atomic():
        delivered = WitnessConfirmationNotificationOutbox.objects.select_for_update().get(pk=outbox_id)
        delivered.status = WitnessConfirmationNotificationOutbox.Status.DELIVERED
        delivered.delivered_at = timezone.now()
        delivered.last_error = ''
        delivered.save(update_fields=['status', 'delivered_at', 'last_error', 'updated_at'])
    return True


def dispatch_beneficiary_notification(outbox_id):
    now = timezone.now()
    with transaction.atomic():
        outbox = (
            BeneficiaryNotificationOutbox.objects.select_for_update()
            .select_related('release__allocation__beneficiary', 'release__beneficiary__will', 'release__beneficiary__beneficiary_user', 'release__case')
            .filter(pk=outbox_id)
            .first()
        )
        if not outbox or outbox.status == BeneficiaryNotificationOutbox.Status.DELIVERED:
            return False
        if (
            outbox.status in {BeneficiaryNotificationOutbox.Status.PENDING, BeneficiaryNotificationOutbox.Status.FAILED}
            and outbox.available_at > now
        ):
            return False
        if outbox.status == BeneficiaryNotificationOutbox.Status.PROCESSING and outbox.updated_at > now - timedelta(minutes=10):
            return False
        if outbox.release.status != BeneficiaryRelease.Status.AUTHORIZED:
            return False

        raw_token = BeneficiaryRelease.generate_access_token()
        outbox.release.access_token_hash = BeneficiaryRelease.hash_access_token(raw_token)
        outbox.release.token_expires_at = now + timedelta(days=30)
        outbox.release.save(update_fields=['access_token_hash', 'token_expires_at', 'updated_at'])
        outbox.status = BeneficiaryNotificationOutbox.Status.PROCESSING
        outbox.attempt_count += 1
        outbox.last_error = ''
        outbox.save(update_fields=['status', 'attempt_count', 'last_error', 'updated_at'])
        log_audit_event(
            AuditEvent.EventType.SECURITY_ALERT,
            actor=outbox.release.authorized_by,
            target_user=outbox.release.beneficiary_relationship.beneficiary_user,
            details={
                'event': 'beneficiary_notification_attempted',
                'release_id': outbox.release_id,
                'outbox_id': outbox.pk,
                'attempt': outbox.attempt_count,
                'source': 'will_content' if outbox.release.beneficiary_id else 'legacy_allocation',
            },
        )

    claim_url = f"{settings.FRONTEND_BASE_URL.rstrip('/')}/beneficiary/release#token={quote(raw_token)}"
    is_will_content_release = bool(outbox.release.beneficiary_id)
    try:
        if settings.EMAIL_BACKEND == 'django.core.mail.backends.console.EmailBackend':
            raise RuntimeError('A non-console email backend is required for beneficiary release delivery.')
        accepted = send_mail(
            'Your WillChain will information is ready',
            (
                'Information from your will has been authorized for secure access on WillChain SL. '
                'Sign in or create an account to view only the entries linked to your beneficiary record.\n\n'
                if is_will_content_release
                else 'Information has been authorized for secure access on WillChain SL. Sign in or create an account to view your legacy allocation record.\n\n'
            ) + f'Open this secure link: {claim_url}\n\nThis link expires in 30 days.',
            settings.DEFAULT_FROM_EMAIL,
            [outbox.recipient_email],
            fail_silently=False,
        )
        if accepted != 1:
            raise RuntimeError('Notification provider did not accept the message.')
    except Exception as exc:
        with transaction.atomic():
            failed = BeneficiaryNotificationOutbox.objects.select_for_update().get(pk=outbox_id)
            failed.status = BeneficiaryNotificationOutbox.Status.FAILED
            failed.last_error = type(exc).__name__[:128]
            failed.available_at = timezone.now() + timedelta(minutes=min(2 ** min(failed.attempt_count, 10), 1440))
            failed.save(update_fields=['status', 'last_error', 'available_at', 'updated_at'])
            failed.release.access_token_hash = None
            failed.release.token_expires_at = None
            failed.release.save(update_fields=['access_token_hash', 'token_expires_at', 'updated_at'])
            log_audit_event(
                AuditEvent.EventType.SECURITY_ALERT,
                actor=failed.release.authorized_by,
                target_user=failed.release.beneficiary_relationship.beneficiary_user,
                details={'event': 'beneficiary_notification_failed', 'release_id': failed.release_id, 'outbox_id': failed.pk, 'error_type': failed.last_error},
            )
        return False

    with transaction.atomic():
        delivered = BeneficiaryNotificationOutbox.objects.select_for_update().get(pk=outbox_id)
        delivered.status = BeneficiaryNotificationOutbox.Status.DELIVERED
        delivered.delivered_at = timezone.now()
        delivered.last_error = ''
        delivered.save(update_fields=['status', 'delivered_at', 'last_error', 'updated_at'])
        log_audit_event(
            AuditEvent.EventType.SECURITY_ALERT,
            actor=delivered.release.authorized_by,
            target_user=delivered.release.beneficiary_relationship.beneficiary_user,
            details={'event': 'beneficiary_notification_delivered', 'release_id': delivered.release_id, 'outbox_id': delivered.pk},
        )
    return True


def dispatch_verification_status_notification(outbox_id):
    now = timezone.now()
    with transaction.atomic():
        outbox = (
            VerificationStatusNotificationOutbox.objects.select_for_update()
            .select_related('case', 'beneficiary')
            .filter(pk=outbox_id)
            .first()
        )
        if not outbox or outbox.status == VerificationStatusNotificationOutbox.Status.DELIVERED:
            return False
        if (
            outbox.status in {
                VerificationStatusNotificationOutbox.Status.PENDING,
                VerificationStatusNotificationOutbox.Status.FAILED,
            }
            and outbox.available_at > now
        ):
            return False
        if (
            outbox.status == VerificationStatusNotificationOutbox.Status.PROCESSING
            and outbox.updated_at > now - timedelta(minutes=10)
        ):
            return False
        outbox.status = VerificationStatusNotificationOutbox.Status.PROCESSING
        outbox.attempt_count += 1
        outbox.last_error = ''
        outbox.save(update_fields=['status', 'attempt_count', 'last_error', 'updated_at'])

    status_label = dict(VerificationCase.Status.choices).get(outbox.event_status, 'updated')
    greeting = outbox.beneficiary.full_name.strip() or 'Beneficiary'
    try:
        if settings.EMAIL_BACKEND == 'django.core.mail.backends.console.EmailBackend':
            raise RuntimeError('A non-console email backend is required for verification status delivery.')
        accepted = send_mail(
            'WillChain SL — Update Regarding Your Beneficiary Status',
            f'Dear {greeting},\n\n'
            'The legal verification process associated with your beneficiary record has been updated. '
            f'Current stage: {status_label}.\n\n'
            'This update does not grant access to will contents or inheritance information. '
            'Any access remains subject to the required verification and explicit authorization procedures. '
            'Sign in to WillChain SL to review information currently authorized for your account.\n\n'
            'Regards,\nWillChain SL',
            settings.DEFAULT_FROM_EMAIL,
            [outbox.recipient_email],
            fail_silently=False,
        )
        if accepted != 1:
            raise RuntimeError('Notification provider did not accept the message.')
    except Exception as exc:
        with transaction.atomic():
            failed = VerificationStatusNotificationOutbox.objects.select_for_update().get(pk=outbox_id)
            failed.status = VerificationStatusNotificationOutbox.Status.FAILED
            failed.last_error = type(exc).__name__[:128]
            failed.available_at = timezone.now() + timedelta(minutes=min(2 ** min(failed.attempt_count, 10), 1440))
            failed.save(update_fields=['status', 'last_error', 'available_at', 'updated_at'])
        return False

    with transaction.atomic():
        delivered = VerificationStatusNotificationOutbox.objects.select_for_update().get(pk=outbox_id)
        delivered.status = VerificationStatusNotificationOutbox.Status.DELIVERED
        delivered.delivered_at = timezone.now()
        delivered.last_error = ''
        delivered.save(update_fields=['status', 'delivered_at', 'last_error', 'updated_at'])
    return True
 