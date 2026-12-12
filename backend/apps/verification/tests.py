"""
Comprehensive test suite for Module 5: Verification & Legal Workflow.
Covers:
  - OD-1: Executor claim, eligibility assessment, minimum evidence, basis field
  - OD-2: Pre-death review, finalized will requirement, disclosure authorization, separation of audit events
  - OD-3: Minimum evidence per case type, sufficiency flag lawyer-only, storage key privacy
  - OD-4: Intra-case resubmission, new case after rejection with prior case linkage, duplicate prevention
  - OD-5: Lawyer assignment, public serializer privacy (display_name and assigned_at only)
  - OD-6: Module 8 status interface, exclusion of pre-death review, no will content or title
  - Security regressions: unauthenticated/inactive accounts, IDOR isolation, role permissions
"""

import io
import uuid
import tempfile
from types import SimpleNamespace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfWriter
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase

from apps.accounts.models import Invitation, User, WalletIdentity
from apps.audit.models import AuditEvent
from apps.beneficiaries.models import BeneficiaryAllocation, WillBeneficiary
from apps.wills.models import Will
from apps.audit.models import AuditEvent
from .models import BeneficiaryNotificationOutbox, BeneficiaryRelease, CaseEvidence, CaseEvidenceReviewHistory, CaseStatusHistory, CaseWitnessConfirmation, EligibilityAssessment, VerificationCase, VerificationStatusNotificationOutbox, WillDisclosureAuthorization, WitnessConfirmationNotificationOutbox
from .services import dispatch_beneficiary_notification, dispatch_verification_status_notification, dispatch_witness_confirmation_notification
from .services import create_case, enqueue_verification_status_notifications, transition_case_status


def valid_pdf_content():
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


PDF_BYTES = valid_pdf_content()


def make_test_file(name='test_doc.pdf', content=PDF_BYTES, content_type='application/pdf'):
    return SimpleUploadedFile(name, content, content_type=content_type)


class VerificationModuleTests(APITestCase):
    def setUp(self):
        self.temp_storage = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(PRIVATE_DOCUMENT_ROOT=Path(self.temp_storage.name))
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.addCleanup(self.temp_storage.cleanup)

        # Users
        self.owner = self.create_user('owner@example.com', role=User.Role.OWNER)
        self.beneficiary = self.create_user('beneficiary@example.com', role=User.Role.BENEFICIARY)
        self.lawyer = self.create_user('lawyer@example.com', role=User.Role.LAWYER_VERIFIER)
        self.other_lawyer = self.create_user('other_lawyer@example.com', role=User.Role.LAWYER_VERIFIER)
        self.witness = self.create_user('witness@example.com', role=User.Role.WITNESS)
        self.admin = self.create_user('admin@example.com', role=User.Role.ADMINISTRATOR)
        self.unrelated = self.create_user('unrelated@example.com', role=User.Role.MEMBER)

        # Finalized Will
        self.finalized_will = Will.objects.create(
            owner=self.owner,
            title='Last Will and Testament',
            content={'body': 'Confidential will content.'},
            status=Will.Status.DRAFT,
        )
        self.finalized_will.finalize()

        # Draft Will
        self.draft_will = Will.objects.create(
            owner=self.owner,
            title='Draft Will',
            content={'body': 'Draft body.'},
            status=Will.Status.DRAFT,
        )

        # Beneficiary relationship on finalized will
        self.beneficiary_rel = WillBeneficiary.objects.create(
            will=self.finalized_will,
            beneficiary_user=self.beneficiary,
            normalized_email=self.beneficiary.email,
            status=WillBeneficiary.Status.ACTIVE,
        )

    def create_user(self, email, role=User.Role.MEMBER, **overrides):
        values = {
            'first_name': 'Test',
            'last_name': 'User',
            'password': 'Strong-password-123!',
            'account_status': User.AccountStatus.ACTIVE,
            'email_verified': True,
            'role': role,
        }
        values.update(overrides)
        password = values.pop('password')
        user = User.objects.create_user(email=email, password=password, **values)
        if role != User.Role.ADMINISTRATOR:
            wallet_number = getattr(self, '_wallet_number', 0) + 1
            self._wallet_number = wallet_number
            WalletIdentity.objects.create(
                user=user,
                address=f'0x{wallet_number:040x}',
                chain_id=31337,
                wallet_type=WalletIdentity.WalletType.EOA,
                verified_at=timezone.now(),
            )
        return user

    # -------------------------------------------------------------------------
    # OD-1: Executor Claims and Eligibility Assessment
    # -------------------------------------------------------------------------

    def test_claimed_executor_enters_pending_eligibility(self):
        self.client.force_authenticate(self.unrelated)
        url = reverse('verification:case-list')
        response = self.client.post(url, {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'will': self.finalized_will.pk,
            'claimed_executor_basis': 'Named executor in test will clause 4.',
        })
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        case_data = response.data['data']
        self.assertEqual(case_data['status'], VerificationCase.Status.PENDING_ELIGIBILITY)
        self.assertEqual(case_data['claimed_executor_basis'], 'Named executor in test will clause 4.')

    def test_claimed_executor_cannot_access_will_in_pending_state(self):
        self.client.force_authenticate(self.unrelated)
        url = reverse('verification:case-list')
        response = self.client.post(url, {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'will': self.finalized_will.pk,
            'claimed_executor_basis': 'Named executor in test will clause 4.',
        })
        case_id = response.data['data']['id']

        detail_url = reverse('verification:case-detail', kwargs={'pk': case_id})
        detail_res = self.client.get(detail_url)
        self.assertNotIn('content', detail_res.data['data'])
        self.assertNotIn('title', detail_res.data['data'])
        self.assertEqual(detail_res.data['data']['will'], self.finalized_will.pk)

    def test_eligibility_assessment_transitions_to_open_when_eligible(self):
        # Create case
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'will': self.finalized_will.pk,
            'claimed_executor_basis': 'Sole executor',
        })
        case_id = res.data['data']['id']
        case = VerificationCase.objects.get(pk=case_id)
        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.PROBATE_DOCUMENT)
        submitted = self.client.post(reverse('verification:case-submit', kwargs={'pk': case_id}))
        self.assertEqual(submitted.status_code, status.HTTP_200_OK)

        # Assign lawyer via admin
        self.client.force_authenticate(self.admin)
        self.client.post(reverse('verification:case-assign-lawyer', kwargs={'pk': case_id}), {
            'lawyer_id': self.lawyer.pk,
        })

        # Lawyer assesses eligibility as True
        self.client.force_authenticate(self.lawyer)
        assess_url = reverse('verification:case-assess-eligibility', kwargs={'pk': case_id})
        assess_res = self.client.post(assess_url, {
            'is_eligible': True,
            'notes': 'Letters of administration verified.',
        })
        self.assertEqual(assess_res.status_code, status.HTTP_200_OK)

        case = VerificationCase.objects.get(pk=case_id)
        self.assertEqual(case.status, VerificationCase.Status.OPEN)

    def test_ineligible_executor_transitions_to_rejected(self):
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'will': self.finalized_will.pk,
            'claimed_executor_basis': 'Purported executor',
        })
        case_id = res.data['data']['id']
        case = VerificationCase.objects.get(pk=case_id)
        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.IDENTITY_DOCUMENT)
        submitted = self.client.post(reverse('verification:case-submit', kwargs={'pk': case_id}))
        self.assertEqual(submitted.status_code, status.HTTP_200_OK)

        # Assign lawyer
        self.client.force_authenticate(self.admin)
        self.client.post(reverse('verification:case-assign-lawyer', kwargs={'pk': case_id}), {
            'lawyer_id': self.lawyer.pk,
        })

        # Lawyer rejects eligibility
        self.client.force_authenticate(self.lawyer)
        assess_res = self.client.post(reverse('verification:case-assess-eligibility', kwargs={'pk': case_id}), {
            'is_eligible': False,
            'notes': 'Insufficient grant of probate evidence.',
        })
        self.assertEqual(assess_res.status_code, status.HTTP_200_OK)

        case = VerificationCase.objects.get(pk=case_id)
        self.assertEqual(case.status, VerificationCase.Status.REJECTED)

    def test_non_lawyer_cannot_assess_eligibility(self):
        case = VerificationCase.objects.create(
            initiator=self.unrelated,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            status=VerificationCase.Status.PENDING_ELIGIBILITY,
            assigned_lawyer=self.lawyer,
        )
        self.client.force_authenticate(self.owner)
        url = reverse('verification:case-assess-eligibility', kwargs={'pk': case.pk})
        res = self.client.post(url, {'is_eligible': True})
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_different_lawyer_cannot_assess_eligibility(self):
        case = VerificationCase.objects.create(
            initiator=self.unrelated,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            status=VerificationCase.Status.PENDING_ELIGIBILITY,
            assigned_lawyer=self.lawyer,
        )
        self.client.force_authenticate(self.other_lawyer)
        url = reverse('verification:case-assess-eligibility', kwargs={'pk': case.pk})
        res = self.client.post(url, {'is_eligible': True})
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_executor_claim_requires_minimum_evidence_to_submit(self):
        case = VerificationCase.objects.create(
            initiator=self.unrelated,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            status=VerificationCase.Status.PENDING_ELIGIBILITY,
        )
        self.client.force_authenticate(self.unrelated)
        url = reverse('verification:case-submit', kwargs={'pk': case.pk})
        res = self.client.post(url)
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    # -------------------------------------------------------------------------
    # OD-2: Pre-Death Review Workflow and Disclosure
    # -------------------------------------------------------------------------

    def test_pre_death_review_requires_owner(self):
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.finalized_will.pk,
        })
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_assigned_lawyer_starts_post_death_case_and_must_submit_death_certificate(self):
        payload = {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED,
            'will': self.finalized_will.pk,
        }
        self.client.force_authenticate(self.other_lawyer)
        denied = self.client.post(reverse('verification:case-list'), payload)
        self.assertEqual(denied.status_code, status.HTTP_403_FORBIDDEN)

        Invitation.objects.create(
            inviter=self.owner,
            accepted_user=self.lawyer,
            will=self.finalized_will,
            email=self.lawyer.email,
            role=Invitation.RoleChoices.LAWYER_VERIFIER,
            status=Invitation.Status.ACCEPTED,
            accepted_at=timezone.now(),
        )
        self.client.force_authenticate(self.lawyer)
        created = self.client.post(reverse('verification:case-list'), payload)
        self.assertEqual(created.status_code, status.HTTP_201_CREATED, created.data)
        case_id = created.data['data']['id']
        self.assertEqual(created.data['data']['assigned_lawyer_id'], self.lawyer.pk)
        self.assertEqual(created.data['data']['submission_type'], VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED)

        case = VerificationCase.objects.get(pk=case_id)
        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.IDENTITY_DOCUMENT)
        missing_death_certificate = self.client.post(reverse('verification:case-submit', kwargs={'pk': case_id}))
        self.assertEqual(missing_death_certificate.status_code, status.HTTP_400_BAD_REQUEST)

        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE)
        submitted = self.client.post(reverse('verification:case-submit', kwargs={'pk': case_id}))
        self.assertEqual(submitted.status_code, status.HTTP_200_OK, submitted.data)

        self.client.force_authenticate(self.owner)
        owner_cases = self.client.get(reverse('verification:case-list'))
        self.assertIn(case_id, [item['id'] for item in owner_cases.data['data']])
        owner_detail = self.client.get(reverse('verification:case-detail', kwargs={'pk': case_id}))
        self.assertEqual(owner_detail.status_code, status.HTTP_200_OK)

    def test_pre_death_review_requires_finalized_will(self):
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.draft_will.pk,
        })
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_duplicate_pre_death_case_rejected(self):
        self.client.force_authenticate(self.owner)
        res1 = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.finalized_will.pk,
        })
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)

        res2 = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.finalized_will.pk,
        })
        self.assertEqual(res2.status_code, status.HTTP_400_BAD_REQUEST)

    def test_approved_post_death_will_cannot_create_a_second_verification_case(self):
        VerificationCase.objects.create(
            initiator=self.owner,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED,
            status=VerificationCase.Status.APPROVED,
            assigned_lawyer=self.lawyer,
        )
        self.client.force_authenticate(self.lawyer)
        response = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.LEGAL_VERIFIER_INITIATED,
            'will': self.finalized_will.pk,
        })
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn(
            'already been approved',
            str(response.data),
        )

    def test_lawyer_assignment_does_not_expose_will_title_or_content(self):
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.finalized_will.pk,
        })
        case_id = res.data['data']['id']

        self.client.force_authenticate(self.admin)
        self.client.post(reverse('verification:case-assign-lawyer', kwargs={'pk': case_id}), {
            'lawyer_id': self.lawyer.pk,
        })

        self.client.force_authenticate(self.lawyer)
        detail_res = self.client.get(reverse('verification:case-detail', kwargs={'pk': case_id}))
        self.assertNotIn('title', detail_res.data['data'])
        self.assertNotIn('content', detail_res.data['data'])
        self.assertEqual(detail_res.data['data']['will'], self.finalized_will.pk)

    def test_owner_assigns_accepted_will_scoped_lawyer_without_changing_global_role(self):
        invited_lawyer = self.create_user('invited-lawyer-owner@example.com', role=User.Role.OWNER)
        invitation = Invitation.objects.create(
            inviter=self.owner,
            accepted_user=invited_lawyer,
            will=self.finalized_will,
            email=invited_lawyer.email,
            role=Invitation.RoleChoices.LAWYER_VERIFIER,
            status=Invitation.Status.ACCEPTED,
            accepted_at=timezone.now(),
        )
        self.client.force_authenticate(self.owner)
        created_case = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.finalized_will.pk,
        })
        case_id = created_case.data['data']['id']

        assignment_response = self.client.post(
            reverse('verification:case-assign-invited-lawyer', kwargs={'pk': case_id}),
            {'invitation_id': invitation.pk},
            format='json',
        )

        self.assertEqual(assignment_response.status_code, status.HTTP_200_OK)
        self.assertEqual(assignment_response.data['data']['initiator_id'], self.owner.pk)
        self.assertEqual(assignment_response.data['data']['assigned_lawyer_id'], invited_lawyer.pk)
        invited_lawyer.refresh_from_db()
        self.assertEqual(invited_lawyer.role, User.Role.OWNER)

        self.client.force_authenticate(invited_lawyer)
        case_list = self.client.get(reverse('verification:case-list'))
        self.assertIn(case_id, [item['id'] for item in case_list.data['data']])
        case_detail = self.client.get(reverse('verification:case-detail', kwargs={'pk': case_id}))
        self.assertEqual(case_detail.status_code, status.HTTP_200_OK)
        self.assertNotIn('content', case_detail.data['data'])
        self.assertNotIn('title', case_detail.data['data'])
        will_response = self.client.get(reverse('wills:will-lawyer-view', args=[self.finalized_will.pk]))
        self.assertEqual(will_response.status_code, status.HTTP_200_OK)

        self.client.force_authenticate(self.owner)
        disclosure_response = self.client.post(
            reverse('verification:case-authorize-disclosure', kwargs={'pk': case_id}),
            {'file': make_test_file('owner-approved-copy.pdf')},
            format='multipart',
        )
        self.assertEqual(disclosure_response.status_code, status.HTTP_200_OK)
        self.client.force_authenticate(invited_lawyer)
        authorized_will_response = self.client.get(reverse('wills:will-lawyer-view', args=[self.finalized_will.pk]))
        self.assertEqual(authorized_will_response.status_code, status.HTTP_200_OK)
        self.assertEqual(authorized_will_response.data['data']['content']['body'], 'Confidential will content.')
        self.assertEqual(
            self.client.patch(
                reverse('wills:will-detail', args=[self.finalized_will.pk]),
                {'title': 'Changed by legal reviewer'},
                format='json',
            ).status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_owner_can_authorize_disclosure_and_creates_separate_audit_events(self):
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.finalized_will.pk,
        })
        case_id = res.data['data']['id']

        initial_auth_events = AuditEvent.objects.filter(
            event_type=AuditEvent.EventType.WILL_DISCLOSURE_AUTHORIZED
        ).count()
        initial_upload_events = AuditEvent.objects.filter(
            event_type=AuditEvent.EventType.VERIFICATION_EVIDENCE_UPLOADED
        ).count()

        upload = make_test_file('will_copy.pdf')
        auth_url = reverse('verification:case-authorize-disclosure', kwargs={'pk': case_id})
        auth_res = self.client.post(auth_url, {'file': upload}, format='multipart')
        self.assertEqual(auth_res.status_code, status.HTTP_200_OK)

        self.assertEqual(
            AuditEvent.objects.filter(event_type=AuditEvent.EventType.WILL_DISCLOSURE_AUTHORIZED).count(),
            initial_auth_events + 1,
        )
        self.assertEqual(
            AuditEvent.objects.filter(event_type=AuditEvent.EventType.VERIFICATION_EVIDENCE_UPLOADED).count(),
            initial_upload_events + 1,
        )

    def test_lawyer_download_disclosure_respects_revocation(self):
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.finalized_will.pk,
        })
        case_id = res.data['data']['id']

        # Authorize disclosure
        upload = make_test_file('will_copy.pdf')
        self.client.post(reverse('verification:case-authorize-disclosure', kwargs={'pk': case_id}), {'file': upload}, format='multipart')

        # Assign lawyer
        self.client.force_authenticate(self.admin)
        self.client.post(reverse('verification:case-assign-lawyer', kwargs={'pk': case_id}), {'lawyer_id': self.lawyer.pk})

        # Lawyer downloads active disclosure
        self.client.force_authenticate(self.lawyer)
        dl_url = reverse('verification:case-disclosure-download', kwargs={'pk': case_id})
        dl_res = self.client.get(dl_url)
        self.assertEqual(dl_res.status_code, status.HTTP_200_OK)
        # Consume streaming content and close response to release Windows file lock
        _ = b''.join(dl_res.streaming_content)
        dl_res.close()

        # Owner revokes
        self.client.force_authenticate(self.owner)
        revoke_url = reverse('verification:case-revoke-disclosure', kwargs={'pk': case_id})
        rev_res = self.client.post(revoke_url)
        self.assertEqual(rev_res.status_code, status.HTTP_200_OK)

        # Lawyer download is now forbidden
        self.client.force_authenticate(self.lawyer)
        dl_res2 = self.client.get(dl_url)
        self.assertEqual(dl_res2.status_code, status.HTTP_403_FORBIDDEN)

    def test_disclosure_not_permitted_for_post_death_case(self):
        case = VerificationCase.objects.create(
            initiator=self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.OPEN,
        )
        self.client.force_authenticate(self.owner)
        url = reverse('verification:case-authorize-disclosure', kwargs={'pk': case.pk})
        res = self.client.post(url, {'file': make_test_file()}, format='multipart')
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    # -------------------------------------------------------------------------
    # OD-3: Minimum Evidence and Lawyer Sufficiency
    # -------------------------------------------------------------------------

    def test_case_initiation_and_evidence_upload(self):
        self.client.force_authenticate(self.beneficiary)
        case_res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            'will': self.finalized_will.pk,
        })
        case_id = case_res.data['data']['id']

        # Upload evidence
        ev_url = reverse('verification:case-evidence', kwargs={'pk': case_id})
        ev_res = self.client.post(ev_url, {
            'evidence_type': CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
            'description': 'Official death certificate',
            'file': make_test_file('death_cert.pdf'),
        }, format='multipart')
        self.assertEqual(ev_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(ev_res.data['data']['sufficiency_flag'], False)
        self.assertNotIn('storage_key', ev_res.data['data'])

    def test_case_cannot_be_submitted_without_minimum_evidence(self):
        self.client.force_authenticate(self.beneficiary)
        case_res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            'will': self.finalized_will.pk,
        })
        case_id = case_res.data['data']['id']

        sub_url = reverse('verification:case-submit', kwargs={'pk': case_id})
        sub_res = self.client.post(sub_url)
        self.assertEqual(sub_res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_post_death_review_cannot_begin_before_evidence_submission(self):
        case = VerificationCase.objects.create(
            initiator=self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.OPEN,
            assigned_lawyer=self.lawyer,
        )
        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE)
        self.client.force_authenticate(self.lawyer)

        response = self.client.post(reverse('verification:case-begin-review', kwargs={'pk': case.pk}))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.OPEN)

    def test_submit_records_timestamp_and_is_idempotent(self):
        case = VerificationCase.objects.create(
            initiator=self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.OPEN,
        )
        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE)
        self.client.force_authenticate(self.beneficiary)
        url = reverse('verification:case-submit', kwargs={'pk': case.pk})

        first = self.client.post(url)
        second = self.client.post(url)

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        case.refresh_from_db()
        self.assertIsNotNone(case.submitted_at)
        self.assertEqual(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.VERIFICATION_CASE_SUBMITTED,
                details__case_id=case.pk,
            ).count(),
            1,
        )

    def test_evidence_review_reasons_and_approval_gate(self):
        case = self._make_post_death_case()
        evidence = case.evidence.get()
        self.client.force_authenticate(self.lawyer)
        self.assertEqual(
            self.client.post(reverse('verification:case-begin-review', kwargs={'pk': case.pk})).status_code,
            status.HTTP_200_OK,
        )
        review_url = reverse('verification:case-evidence-review', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk})

        missing_reason = self.client.post(review_url, {'review_status': CaseEvidence.ReviewStatus.REJECTED})
        self.assertEqual(missing_reason.status_code, status.HTTP_400_BAD_REQUEST)
        not_reviewed = self.client.post(
            reverse('verification:case-decision', kwargs={'pk': case.pk}),
            {'decision': VerificationCase.Status.APPROVED, 'notes': 'Reviewed the submitted case.'},
        )
        self.assertEqual(not_reviewed.status_code, status.HTTP_400_BAD_REQUEST)

        accepted = self.client.post(review_url, {'review_status': CaseEvidence.ReviewStatus.ACCEPTED})
        self.assertEqual(accepted.status_code, status.HTTP_200_OK)
        evidence.refresh_from_db()
        self.assertEqual(evidence.reviewed_by, self.lawyer)
        self.assertEqual(evidence.review_status, CaseEvidence.ReviewStatus.ACCEPTED)
        self.assertEqual(CaseEvidenceReviewHistory.objects.filter(evidence=evidence).count(), 1)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_approval_requests_each_accepted_witness_once(self):
        case = self._make_post_death_case()
        evidence = case.evidence.get()
        invitation = self.create_accepted_witness_invitation()
        self.client.force_authenticate(self.lawyer)
        self.client.post(reverse('verification:case-begin-review', kwargs={'pk': case.pk}))
        self.client.post(
            reverse('verification:case-evidence-review', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk}),
            {'review_status': CaseEvidence.ReviewStatus.ACCEPTED},
        )

        with self.captureOnCommitCallbacks(execute=True):
            decision = self.client.post(
                reverse('verification:case-decision', kwargs={'pk': case.pk}),
                {'decision': VerificationCase.Status.APPROVED, 'notes': 'Evidence reviewed and accepted.'},
            )

        self.assertEqual(decision.status_code, status.HTTP_200_OK, decision.data)
        confirmation = CaseWitnessConfirmation.objects.get(case=case, invitation=invitation)
        self.assertEqual(confirmation.status, CaseWitnessConfirmation.Status.PENDING)
        self.assertEqual(WitnessConfirmationNotificationOutbox.objects.filter(confirmation=confirmation).count(), 1)
        self.assertTrue(AuditEvent.objects.filter(
            event_type=AuditEvent.EventType.VERIFICATION_DECISION_RECORDED,
            details__case_id=case.pk,
        ).exists())

    def test_witness_can_respond_only_to_own_post_death_confirmation(self):
        case = self._create_approved_post_death_case()
        confirmation = CaseWitnessConfirmation.objects.get(case=case)
        confirmation.status = CaseWitnessConfirmation.Status.PENDING
        confirmation.statement = ''
        confirmation.responded_at = None
        confirmation.save(update_fields=['status', 'statement', 'responded_at'])
        self.client.force_authenticate(self.witness)

        def submit_signed_confirmation(*args, **kwargs):
            confirmation.status = CaseWitnessConfirmation.Status.CONFIRMED
            confirmation.responded_at = timezone.now()
            confirmation.statement = kwargs['statement']
            confirmation.save(update_fields=['status', 'responded_at', 'statement'])
            return SimpleNamespace(
                status='CONFIRMED',
                transaction_hash='0x' + 'ab' * 32,
                confirmations=1,
            )

        with patch(
            'apps.verification.views.submit_witness_confirmation',
            side_effect=submit_signed_confirmation,
        ):
            response = self.client.post(
                reverse('verification:witness-confirmation-response', kwargs={'pk': confirmation.pk}),
                {
                    'decision': CaseWitnessConfirmation.Status.CONFIRMED,
                    'statement': 'I witnessed the owner signing the will.',
                    'signature': '0x' + 'ab' * 65,
                    'nonce': 0,
                    'deadline': int((timezone.now() + timedelta(minutes=10)).timestamp()),
                },
                format='json',
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        confirmation.refresh_from_db()
        self.assertEqual(confirmation.status, CaseWitnessConfirmation.Status.CONFIRMED)
        self.assertIsNotNone(confirmation.responded_at)

        self.client.force_authenticate(self.other_lawyer)
        denied = self.client.post(
            reverse('verification:witness-confirmation-response', kwargs={'pk': confirmation.pk}),
            {'decision': CaseWitnessConfirmation.Status.CONFIRMED},
            format='json',
        )
        self.assertEqual(denied.status_code, status.HTTP_404_NOT_FOUND)

    def test_sufficiency_flag_set_by_lawyer_only(self):
        case = VerificationCase.objects.create(
            initiator=self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.OPEN,
            assigned_lawyer=self.lawyer,
        )
        evidence = CaseEvidence.objects.create(
            case=case,
            uploaded_by=self.beneficiary,
            evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
            original_filename='cert.pdf',
            storage_key='a' * 64 + '.pdf',
            media_type='application/pdf',
            file_size=1024,
            checksum_sha256='b' * 64,
            sufficiency_flag=False,
        )

        suff_url = reverse('verification:case-evidence-sufficiency', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk})

        # Beneficiary cannot set sufficiency
        self.client.force_authenticate(self.beneficiary)
        res_ben = self.client.post(suff_url, {'sufficiency_flag': True})
        self.assertEqual(res_ben.status_code, status.HTTP_403_FORBIDDEN)

        # Assigned lawyer can set sufficiency
        self.client.force_authenticate(self.lawyer)
        res_law = self.client.post(suff_url, {'sufficiency_flag': True})
        self.assertEqual(res_law.status_code, status.HTTP_200_OK)
        self.assertTrue(res_law.data['data']['sufficiency_flag'])

    # -------------------------------------------------------------------------
    # OD-4: Controlled Resubmission and New Cases
    # -------------------------------------------------------------------------

    def test_resubmission_within_case(self):
        case = VerificationCase.objects.create(
            initiator=self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.INFORMATION_REQUIRED,
            assigned_lawyer=self.lawyer,
        )
        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE)
        self.client.force_authenticate(self.beneficiary)
        url = reverse('verification:case-resubmit', kwargs={'pk': case.pk})
        res = self.client.post(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.OPEN)

    def test_new_case_after_rejection_links_prior_case(self):
        prior_case = VerificationCase.objects.create(
            initiator=self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.REJECTED,
        )

        self.client.force_authenticate(self.beneficiary)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            'will': self.finalized_will.pk,
            'linked_prior_case': prior_case.pk,
        })
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res.data['data']['linked_prior_case'], prior_case.pk)

    # -------------------------------------------------------------------------
    # OD-5: Assigned Lawyer Identity Privacy
    # -------------------------------------------------------------------------

    def test_assigned_lawyer_public_serializer_exposes_only_approved_fields(self):
        case = VerificationCase.objects.create(
            initiator=self.owner,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.PRE_DEATH_REVIEW,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.OPEN,
            assigned_lawyer=self.lawyer,
        )
        self.client.force_authenticate(self.owner)
        res = self.client.get(reverse('verification:case-detail', kwargs={'pk': case.pk}))
        lawyer_display = res.data['data']['assigned_lawyer_display']
        self.assertIsNotNone(lawyer_display)
        self.assertIn('display_name', lawyer_display)
        self.assertIn('assigned_at', lawyer_display)
        self.assertNotIn('email', lawyer_display)
        self.assertNotIn('phone_number', lawyer_display)
        self.assertNotIn('avatar', lawyer_display)
        self.assertNotIn('id', lawyer_display)

    # -------------------------------------------------------------------------
    # OD-6: Module 8 Release Conditions Separation
    # -------------------------------------------------------------------------

    def test_module8_status_endpoint_returns_only_approved_post_death_cases(self):
        # Create and approve a POST_DEATH_VERIFY case
        case = VerificationCase.objects.create(
            initiator=self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.APPROVED,
            assigned_lawyer=self.lawyer,
        )

        self.client.force_authenticate(self.beneficiary)
        url = reverse('verification:will-verification-status', kwargs={'will_pk': self.finalized_will.pk})
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.data['data']
        self.assertEqual(data['case_id'], case.pk)
        self.assertEqual(data['will_id'], self.finalized_will.pk)
        self.assertEqual(data['status'], VerificationCase.Status.APPROVED)
        self.assertNotIn('title', data)
        self.assertNotIn('content', data)

    def test_pre_death_review_approval_not_returned_by_module8_endpoint(self):
        # Create and approve a PRE_DEATH_REVIEW case
        VerificationCase.objects.create(
            initiator=self.owner,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.PRE_DEATH_REVIEW,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.APPROVED,
            assigned_lawyer=self.lawyer,
        )

        self.client.force_authenticate(self.owner)
        url = reverse('verification:will-verification-status', kwargs={'will_pk': self.finalized_will.pk})
        res = self.client.get(url)
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    # -------------------------------------------------------------------------
    # Security Regressions
    # -------------------------------------------------------------------------

    def test_unauthenticated_user_cannot_access_cases(self):
        self.client.logout()
        res = self.client.get(reverse('verification:case-list'))
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_inactive_account_cannot_access_verification(self):
        inactive_user = self.create_user(
            'inactive@example.com',
            account_status=User.AccountStatus.INACTIVE,
        )
        self.client.force_authenticate(inactive_user)
        res = self.client.get(reverse('verification:case-list'))
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_idor_case_not_visible_to_unrelated_user(self):
        case = VerificationCase.objects.create(
            initiator=self.owner,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.PRE_DEATH_REVIEW,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.OPEN,
        )
        self.client.force_authenticate(self.unrelated)
        res = self.client.get(reverse('verification:case-detail', kwargs={'pk': case.pk}))
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    # -------------------------------------------------------------------------
    # CRITICAL-1: Pre-death Evidence Download Authorization Gating
    # -------------------------------------------------------------------------

    def _create_pre_death_case_with_evidence(self):
        """Helper to set up a pre-death review case, assigned lawyer, and uploaded evidence."""
        self.client.force_authenticate(self.owner)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.PRE_DEATH_REVIEW,
            'submission_type': VerificationCase.SubmissionType.OWNER_INITIATED,
            'will': self.finalized_will.pk,
        })
        case_id = res.data['data']['id']

        # Upload evidence
        ev_upload = make_test_file('owner_evidence.pdf')
        ev_res = self.client.post(
            reverse('verification:case-evidence', kwargs={'pk': case_id}),
            {
                'evidence_type': CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
                'description': 'Testator national ID copy',
                'file': ev_upload,
            },
            format='multipart',
        )
        evidence_id = ev_res.data['data']['id']

        # Assign lawyer via admin
        self.client.force_authenticate(self.admin)
        self.client.post(
            reverse('verification:case-assign-lawyer', kwargs={'pk': case_id}),
            {'lawyer_id': self.lawyer.pk},
        )

        return case_id, evidence_id

    def test_assigned_lawyer_cannot_download_pre_death_evidence_when_disclosure_never_authorized(self):
        case_id, evidence_id = self._create_pre_death_case_with_evidence()

        # Assigned lawyer attempts to download evidence without disclosure authorization: expect 403
        self.client.force_authenticate(self.lawyer)
        dl_url = reverse('verification:case-evidence-download', kwargs={'pk': case_id, 'evidence_pk': evidence_id})
        dl_res = self.client.get(dl_url)
        try:
            self.assertEqual(dl_res.status_code, status.HTTP_403_FORBIDDEN)
        finally:
            if hasattr(dl_res, 'streaming_content'):
                _ = b''.join(dl_res.streaming_content)
            dl_res.close()

    def test_assigned_lawyer_cannot_download_pre_death_evidence_after_disclosure_revoked(self):
        case_id, evidence_id = self._create_pre_death_case_with_evidence()

        # Authorize disclosure
        self.client.force_authenticate(self.owner)
        upload = make_test_file('will_copy.pdf')
        auth_res = self.client.post(
            reverse('verification:case-authorize-disclosure', kwargs={'pk': case_id}),
            {'file': upload},
            format='multipart',
        )
        self.assertEqual(auth_res.status_code, status.HTTP_200_OK)

        # Owner revokes disclosure
        revoke_res = self.client.post(
            reverse('verification:case-revoke-disclosure', kwargs={'pk': case_id})
        )
        self.assertEqual(revoke_res.status_code, status.HTTP_200_OK)

        # Assigned lawyer attempts to download evidence after revocation: expect 403
        self.client.force_authenticate(self.lawyer)
        dl_url = reverse('verification:case-evidence-download', kwargs={'pk': case_id, 'evidence_pk': evidence_id})
        dl_res = self.client.get(dl_url)
        try:
            self.assertEqual(dl_res.status_code, status.HTTP_403_FORBIDDEN)
        finally:
            if hasattr(dl_res, 'streaming_content'):
                _ = b''.join(dl_res.streaming_content)
            dl_res.close()

    def test_owner_can_download_own_pre_death_evidence(self):
        case_id, evidence_id = self._create_pre_death_case_with_evidence()

        # Owner downloads their own evidence: expect 200
        self.client.force_authenticate(self.owner)
        dl_url = reverse('verification:case-evidence-download', kwargs={'pk': case_id, 'evidence_pk': evidence_id})
        dl_res = self.client.get(dl_url)
        try:
            self.assertEqual(dl_res.status_code, status.HTTP_200_OK)
        finally:
            if hasattr(dl_res, 'streaming_content'):
                _ = b''.join(dl_res.streaming_content)
            dl_res.close()

    def test_assigned_lawyer_can_download_pre_death_evidence_with_active_disclosure(self):
        case_id, evidence_id = self._create_pre_death_case_with_evidence()

        # Authorize disclosure
        self.client.force_authenticate(self.owner)
        upload = make_test_file('will_copy.pdf')
        auth_res = self.client.post(
            reverse('verification:case-authorize-disclosure', kwargs={'pk': case_id}),
            {'file': upload},
            format='multipart',
        )
        self.assertEqual(auth_res.status_code, status.HTTP_200_OK)

        # Assigned lawyer downloads evidence with active disclosure: expect 200
        self.client.force_authenticate(self.lawyer)
        dl_url = reverse('verification:case-evidence-download', kwargs={'pk': case_id, 'evidence_pk': evidence_id})
        dl_res = self.client.get(dl_url)
        try:
            self.assertEqual(dl_res.status_code, status.HTTP_200_OK)
        finally:
            if hasattr(dl_res, 'streaming_content'):
                _ = b''.join(dl_res.streaming_content)
            dl_res.close()

    # -------------------------------------------------------------------------
    # HIGH-1: Module 8 status endpoint object-level authorization scoping
    # -------------------------------------------------------------------------

    def _create_approved_post_death_case(self, initiator=None, lawyer=None):
        """Helper: creates an APPROVED POST_DEATH_VERIFY case on the finalized will."""
        case = VerificationCase.objects.create(
            initiator=initiator or self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.APPROVED,
            assigned_lawyer=lawyer or self.lawyer,
        )
        CaseStatusHistory.objects.create(
            case=case,
            from_status=VerificationCase.Status.UNDER_REVIEW,
            to_status=VerificationCase.Status.APPROVED,
            actor=lawyer or self.lawyer,
            notes='Approved.',
        )
        invitation = self.create_accepted_witness_invitation()
        CaseWitnessConfirmation.objects.create(
            case=case,
            invitation=invitation,
            witness=self.witness,
            status=CaseWitnessConfirmation.Status.CONFIRMED,
            responded_at=timezone.now(),
        )
        return case

    def create_accepted_witness_invitation(self):
        return Invitation.objects.create(
            inviter=self.owner,
            accepted_user=self.witness,
            will=self.finalized_will,
            email=self.witness.email,
            role=Invitation.RoleChoices.WITNESS,
            status=Invitation.Status.ACCEPTED,
            accepted_at=timezone.now(),
        )

    def _status_url(self, will=None):
        return reverse('verification:will-verification-status', kwargs={'will_pk': (will or self.finalized_will).pk})

    def test_module8_status_rejected_by_unrelated_user(self):
        self._create_approved_post_death_case()
        self.client.force_authenticate(self.unrelated)
        res = self.client.get(self._status_url())
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    def test_module8_status_rejected_by_beneficiary_of_the_will(self):
        # A single APPROVED case whose initiator is the will owner. The beneficiary
        # is an active beneficiary on the will but is neither owner, initiator, nor
        # assigned lawyer, so the status must remain hidden from them.
        self._create_approved_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        self.client.force_authenticate(self.beneficiary)
        res = self.client.get(self._status_url())
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    def test_module8_status_allowed_for_will_owner(self):
        self._create_approved_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        self.client.force_authenticate(self.owner)
        res = self.client.get(self._status_url())
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_module8_status_allowed_for_case_initiator(self):
        self._create_approved_post_death_case(initiator=self.beneficiary, lawyer=self.lawyer)
        self.client.force_authenticate(self.beneficiary)
        res = self.client.get(self._status_url())
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_module8_status_allowed_for_assigned_lawyer(self):
        self._create_approved_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        self.client.force_authenticate(self.lawyer)
        res = self.client.get(self._status_url())
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_module8_status_allowed_for_administrator(self):
        self._create_approved_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        self.client.force_authenticate(self.admin)
        res = self.client.get(self._status_url())
        self.assertEqual(res.status_code, status.HTTP_200_OK)

    def test_module8_status_unrelated_user_cannot_enumerate_other_wills(self):
        # A second will owned by another user, with an approved case on it.
        other_owner = self.create_user('other_owner@example.com', role=User.Role.OWNER)
        other_will = Will.objects.create(
            owner=other_owner,
            title='Other Will',
            content={'body': 'other'},
            status=Will.Status.DRAFT,
        )
        other_will.finalize()
        VerificationCase.objects.create(
            initiator=other_owner,
            will=other_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.APPROVED,
            assigned_lawyer=self.lawyer,
        )
        self.client.force_authenticate(self.unrelated)
        res = self.client.get(self._status_url(will=other_will))
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    def test_release_requires_approved_case_and_verified_allocations(self):
        case = self._create_approved_post_death_case()
        allocation = BeneficiaryAllocation.objects.create(
            beneficiary=self.beneficiary_rel,
            allocation_type=BeneficiaryAllocation.AllocationType.SPECIFIC_ITEM,
            description='Family land',
            review_status=BeneficiaryAllocation.ReviewStatus.PENDING,
        )
        self.client.force_authenticate(self.lawyer)
        response = self.client.post(
            reverse('verification:case-authorize-release', kwargs={'pk': case.pk}),
            {'allocation_ids': [allocation.pk]},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_410_GONE)
        self.assertEqual(response.data['error']['code'], 'ALLOCATION_WORKFLOW_RETIRED')
        self.assertFalse(BeneficiaryRelease.objects.filter(allocation=allocation).exists())

    def test_legacy_allocation_release_endpoint_is_retired(self):
        case = self._create_approved_post_death_case()
        allocation = BeneficiaryAllocation.objects.create(
            beneficiary=self.beneficiary_rel,
            allocation_type=BeneficiaryAllocation.AllocationType.SPECIFIC_ITEM,
            description='Verified gift',
            review_status=BeneficiaryAllocation.ReviewStatus.VERIFIED,
            reviewed_by=self.lawyer,
            reviewed_case=case,
            reviewed_at=timezone.now(),
        )
        release_url = reverse('verification:case-authorize-release', kwargs={'pk': case.pk})
        self.client.force_authenticate(self.lawyer)
        blocked = self.client.post(release_url, {'allocation_ids': [allocation.pk]}, format='json')
        self.assertEqual(blocked.status_code, status.HTTP_410_GONE)
        self.assertFalse(BeneficiaryRelease.objects.filter(allocation=allocation).exists())

    def test_release_requires_at_least_one_accepted_witness(self):
        case = VerificationCase.objects.create(
            initiator=self.owner,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.APPROVED,
            assigned_lawyer=self.lawyer,
        )
        allocation = BeneficiaryAllocation.objects.create(
            beneficiary=self.beneficiary_rel,
            allocation_type=BeneficiaryAllocation.AllocationType.SPECIFIC_ITEM,
            description='Gift without witness assignment',
            review_status=BeneficiaryAllocation.ReviewStatus.VERIFIED,
            reviewed_by=self.lawyer,
            reviewed_case=case,
            reviewed_at=timezone.now(),
        )
        self.client.force_authenticate(self.lawyer)
        response = self.client.post(
            reverse('verification:case-authorize-release', kwargs={'pk': case.pk}),
            {'allocation_ids': [allocation.pk]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_410_GONE)
        self.assertFalse(BeneficiaryRelease.objects.filter(allocation=allocation).exists())

    def test_assigned_lawyer_allocation_review_is_bound_to_case(self):
        case = self._make_post_death_case(lawyer=self.lawyer)
        case.status = VerificationCase.Status.UNDER_REVIEW
        case.save(update_fields=['status', 'updated_at'])
        allocation = BeneficiaryAllocation.objects.create(
            beneficiary=self.beneficiary_rel,
            allocation_type=BeneficiaryAllocation.AllocationType.SPECIFIC_ITEM,
            description='Reviewed item',
        )
        self.client.force_authenticate(self.lawyer)
        response = self.client.post(
            reverse('verification:case-allocation-review', kwargs={'pk': case.pk, 'allocation_pk': allocation.pk}),
            {'review_status': 'VERIFIED'},
            format='json',
        )

        self.assertEqual(response.status_code, status.HTTP_410_GONE)
        allocation.refresh_from_db()
        self.assertEqual(allocation.review_status, BeneficiaryAllocation.ReviewStatus.PENDING)
        self.assertIsNone(allocation.reviewed_case)
        self.assertIsNone(allocation.reviewed_by)
        self.assertIsNone(allocation.reviewed_at)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_release_is_explicit_per_allocation_and_idempotent(self):
        case = self._create_approved_post_death_case()
        allocation = BeneficiaryAllocation.objects.create(
            beneficiary=self.beneficiary_rel,
            allocation_type=BeneficiaryAllocation.AllocationType.FIXED_AMOUNT,
            amount='1250.0000',
            currency_code='SLL',
            review_status=BeneficiaryAllocation.ReviewStatus.VERIFIED,
            reviewed_by=self.lawyer,
            reviewed_case=case,
            reviewed_at=timezone.now(),
        )
        url = reverse('verification:case-authorize-release', kwargs={'pk': case.pk})
        self.client.force_authenticate(self.lawyer)
        response = self.client.post(url, {'allocation_ids': [allocation.pk]}, format='json')
        self.assertEqual(response.status_code, status.HTTP_410_GONE)
        self.assertFalse(BeneficiaryRelease.objects.filter(allocation=allocation).exists())

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_failed_release_email_can_be_retried_without_reversing_release(self):
        case = self._create_approved_post_death_case()
        allocation = BeneficiaryAllocation.objects.create(
            beneficiary=self.beneficiary_rel,
            allocation_type=BeneficiaryAllocation.AllocationType.SPECIFIC_ITEM,
            description='Family land',
            review_status=BeneficiaryAllocation.ReviewStatus.VERIFIED,
            reviewed_by=self.lawyer,
            reviewed_case=case,
            reviewed_at=timezone.now(),
        )
        release = BeneficiaryRelease.objects.create(
            case=case,
            allocation=allocation,
            authorized_by=self.lawyer,
            status=BeneficiaryRelease.Status.AUTHORIZED,
        )
        outbox = BeneficiaryNotificationOutbox.objects.create(
            release=release,
            recipient_email=self.beneficiary_rel.normalized_email,
            available_at=timezone.now(),
        )

        with patch('apps.verification.services.send_mail', side_effect=RuntimeError('mail unavailable')):
            self.assertFalse(dispatch_beneficiary_notification(outbox.pk))
        release = BeneficiaryRelease.objects.get(allocation=allocation)
        outbox.refresh_from_db()
        self.assertEqual(release.status, BeneficiaryRelease.Status.AUTHORIZED)
        self.assertEqual(outbox.status, BeneficiaryNotificationOutbox.Status.FAILED)
        self.assertIsNone(release.access_token_hash)

        BeneficiaryNotificationOutbox.objects.filter(pk=outbox.pk).update(available_at=timezone.now() - timedelta(minutes=1))
        with patch('apps.verification.services.send_mail', return_value=1) as send_mail:
            self.assertTrue(dispatch_beneficiary_notification(outbox.pk))
        release.refresh_from_db()
        outbox.refresh_from_db()
        self.assertEqual(release.status, BeneficiaryRelease.Status.AUTHORIZED)
        self.assertEqual(outbox.status, BeneficiaryNotificationOutbox.Status.DELIVERED)
        self.assertIsNotNone(release.access_token_hash)
        self.assertEqual(send_mail.call_count, 1)
        self.assertNotIn('Family land', send_mail.call_args.args[1])

    def _set_named_will_gifts(self):
        self.finalized_will.content = {
            'beneficiaries': [
                {'full_name': 'Test User', 'relationship': 'Child', 'notes': 'Private note', 'contact': 'do-not-return@example.com'},
                {'full_name': 'Second User', 'relationship': 'Sibling'},
            ],
            'gifts': [
                {'beneficiary_name': 'Test User', 'description': 'Family land', 'conditions': 'Maintain the home.'},
                {'beneficiary_name': 'Second User', 'description': 'Farm equipment'},
            ],
            'residual_estate': 'Do not expose this shared text.',
        }
        self.finalized_will.save(update_fields=['content', 'updated_at'])
        self.beneficiary_rel.full_name = 'Test User'
        self.beneficiary_rel.identity_verification_status = WillBeneficiary.IdentityVerificationStatus.VERIFIED
        self.beneficiary_rel.save(update_fields=['full_name', 'identity_verification_status', 'updated_at'])
        second_user = self.create_user('second-beneficiary@example.com', role=User.Role.BENEFICIARY)
        second_relationship = WillBeneficiary.objects.create(
            will=self.finalized_will,
            beneficiary_user=second_user,
            normalized_email=second_user.email,
            full_name='Second User',
            status=WillBeneficiary.Status.ACTIVE,
            identity_verification_status=WillBeneficiary.IdentityVerificationStatus.VERIFIED,
        )
        return second_user, second_relationship

    def test_administrator_cannot_view_private_beneficiary_will_entries(self):
        case = self._create_approved_post_death_case()
        self.client.force_authenticate(self.admin)
        response = self.client.get(
            reverse('verification:case-beneficiary-will-content', kwargs={'pk': case.pk}),
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_named_entry_review_does_not_create_database_only_release(self):
        _, second_relationship = self._set_named_will_gifts()
        case = self._create_approved_post_death_case()
        list_url = reverse('verification:case-beneficiary-will-content', kwargs={'pk': case.pk})
        self.client.force_authenticate(self.lawyer)
        review_entries = self.client.get(list_url)
        self.assertEqual(review_entries.status_code, status.HTTP_200_OK)
        first_entry = next(item for item in review_entries.data['data'] if item['beneficiary_id'] == self.beneficiary_rel.pk)
        self.assertEqual([gift['description'] for gift in first_entry['gifts']], ['Family land'])
        self.assertNotIn('contact', first_entry['beneficiary_entries'][0])
        self.assertNotIn('residual_estate', str(review_entries.data))

        authorize_url = reverse('verification:case-authorize-will-content-release', kwargs={'pk': case.pk})
        blocked = self.client.post(authorize_url, {'beneficiary_ids': [self.beneficiary_rel.pk]}, format='json')
        self.assertEqual(blocked.status_code, status.HTTP_410_GONE)
        self.assertEqual(blocked.data['error']['code'], 'WORKFLOW_SIGNATURE_REQUIRED')
        self.assertFalse(BeneficiaryRelease.objects.filter(beneficiary=self.beneficiary_rel).exists())

        review_url = reverse(
            'verification:case-beneficiary-will-content-review',
            kwargs={'pk': case.pk, 'beneficiary_pk': self.beneficiary_rel.pk},
        )
        second_review_url = reverse(
            'verification:case-beneficiary-will-content-review',
            kwargs={'pk': case.pk, 'beneficiary_pk': second_relationship.pk},
        )
        self.assertEqual(self.client.post(review_url, {'review_status': 'VERIFIED'}, format='json').status_code, status.HTTP_200_OK)
        self.assertEqual(self.client.post(second_review_url, {'review_status': 'VERIFIED'}, format='json').status_code, status.HTTP_200_OK)

        still_blocked = self.client.post(
            authorize_url,
            {'beneficiary_ids': [self.beneficiary_rel.pk, second_relationship.pk]},
            format='json',
        )
        self.assertEqual(still_blocked.status_code, status.HTTP_410_GONE)
        self.assertFalse(BeneficiaryRelease.objects.filter(beneficiary__in=[self.beneficiary_rel, second_relationship]).exists())

        self.client.force_authenticate(self.beneficiary)
        beneficiary_entries = self.client.get(reverse('beneficiaries:my-beneficiary-will-content'))
        self.assertEqual(beneficiary_entries.status_code, status.HTTP_200_OK)
        self.assertEqual(beneficiary_entries.data['data'], [])

    def test_duplicate_beneficiary_names_are_blocked_from_will_entry_release(self):
        self._set_named_will_gifts()
        duplicate = WillBeneficiary.objects.create(
            will=self.finalized_will,
            normalized_email='duplicate-beneficiary@example.com',
            full_name=' Test   User ',
            status=WillBeneficiary.Status.PENDING,
        )
        case = self._create_approved_post_death_case()
        self.client.force_authenticate(self.lawyer)
        listed = self.client.get(reverse('verification:case-beneficiary-will-content', kwargs={'pk': case.pk}))
        beneficiary_entry = next(item for item in listed.data['data'] if item['beneficiary_id'] == self.beneficiary_rel.pk)
        self.assertFalse(beneficiary_entry['eligible'])
        self.assertIn('More than one', beneficiary_entry['reason'])

        response = self.client.post(
            reverse(
                'verification:case-beneficiary-will-content-review',
                kwargs={'pk': case.pk, 'beneficiary_pk': duplicate.pk},
            ),
            {'review_status': 'VERIFIED'},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(BeneficiaryRelease.objects.filter(beneficiary=duplicate).exists())

    def test_legacy_release_endpoint_cannot_bypass_workflow_signature(self):
        self._set_named_will_gifts()
        case = VerificationCase.objects.create(
            initiator=self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.APPROVED,
            assigned_lawyer=self.lawyer,
        )
        self.beneficiary_rel.will_entry_review_status = WillBeneficiary.WillEntryReviewStatus.VERIFIED
        self.beneficiary_rel.will_entry_reviewed_by = self.lawyer
        self.beneficiary_rel.will_entry_reviewed_case = case
        self.beneficiary_rel.will_entry_reviewed_at = timezone.now()
        self.beneficiary_rel.save(update_fields=[
            'will_entry_review_status',
            'will_entry_reviewed_by',
            'will_entry_reviewed_case',
            'will_entry_reviewed_at',
            'updated_at',
        ])

        self.client.force_authenticate(self.lawyer)
        response = self.client.post(
            reverse('verification:case-authorize-will-content-release', kwargs={'pk': case.pk}),
            {'beneficiary_ids': [self.beneficiary_rel.pk]},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_410_GONE)
        self.assertEqual(response.data['error']['code'], 'WORKFLOW_SIGNATURE_REQUIRED')
        self.assertFalse(BeneficiaryRelease.objects.filter(beneficiary=self.beneficiary_rel).exists())

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_verification_status_updates_notify_each_beneficiary_without_granting_access(self):
        second_relationship = WillBeneficiary.objects.create(
            will=self.finalized_will,
            normalized_email='second-beneficiary@example.test',
            full_name='Second Beneficiary',
            phone_number='+232 77 123 456',
            status=WillBeneficiary.Status.PENDING,
        )
        case = VerificationCase.objects.create(
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.OPEN,
            will=self.finalized_will,
            initiator=self.beneficiary,
            assigned_lawyer=self.lawyer,
        )

        with self.captureOnCommitCallbacks(execute=True):
            transition_case_status(case, VerificationCase.Status.UNDER_REVIEW, self.lawyer)

        self.assertEqual(len(mail.outbox), 2)
        outboxes = VerificationStatusNotificationOutbox.objects.filter(case=case).order_by('recipient_email')
        self.assertEqual(outboxes.count(), 2)
        self.assertEqual(
            list(outboxes.values_list('recipient_email', flat=True)),
            ['beneficiary@example.com', 'second-beneficiary@example.test'],
        )
        for message in mail.outbox:
            self.assertIn('under review', message.body.lower())
            self.assertIn('does not grant access', message.body.lower())
            self.assertNotIn('Confidential will content.', message.body)
            if message.to == ['beneficiary@example.com']:
                self.assertNotIn('Second Beneficiary', message.body)
        self.assertFalse(BeneficiaryRelease.objects.filter(case=case).exists())
        self.assertEqual(second_relationship.phone_number, '+232 77 123 456')

        enqueue_verification_status_notifications(case)
        self.assertEqual(VerificationStatusNotificationOutbox.objects.filter(case=case).count(), 2)

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_verification_status_notification_retries_delivery_failures(self):
        case = VerificationCase.objects.create(
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.OPEN,
            will=self.finalized_will,
            initiator=self.beneficiary,
            assigned_lawyer=self.lawyer,
        )
        with self.captureOnCommitCallbacks(execute=False):
            transition_case_status(case, VerificationCase.Status.UNDER_REVIEW, self.lawyer)
        outbox = VerificationStatusNotificationOutbox.objects.get(
            case=case,
            beneficiary=self.beneficiary_rel,
        )

        with patch('apps.verification.services.send_mail', side_effect=RuntimeError('mail unavailable')):
            self.assertFalse(dispatch_verification_status_notification(outbox.pk))
        outbox.refresh_from_db()
        self.assertEqual(outbox.status, VerificationStatusNotificationOutbox.Status.FAILED)
        self.assertEqual(outbox.attempt_count, 1)
        self.assertIsNone(outbox.delivered_at)

        VerificationStatusNotificationOutbox.objects.filter(pk=outbox.pk).update(
            available_at=timezone.now() - timedelta(minutes=1),
        )
        with patch('apps.verification.services.send_mail', return_value=1) as send_mail:
            self.assertTrue(dispatch_verification_status_notification(outbox.pk))
        outbox.refresh_from_db()
        self.assertEqual(outbox.status, VerificationStatusNotificationOutbox.Status.DELIVERED)
        self.assertEqual(outbox.attempt_count, 2)
        self.assertIsNotNone(outbox.delivered_at)
        self.assertEqual(send_mail.call_args.args[3], ['beneficiary@example.com'])

    def test_draft_will_does_not_emit_verification_status_notifications(self):
        relationship = WillBeneficiary.objects.create(
            will=self.draft_will,
            normalized_email='draft-beneficiary@example.test',
            status=WillBeneficiary.Status.PENDING,
        )
        case = VerificationCase.objects.create(
            case_type=VerificationCase.CaseType.PRE_DEATH_REVIEW,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.OPEN,
            will=self.draft_will,
            initiator=self.owner,
            assigned_lawyer=self.lawyer,
        )

        transition_case_status(case, VerificationCase.Status.UNDER_REVIEW, self.lawyer)

        self.assertFalse(
            VerificationStatusNotificationOutbox.objects.filter(
                case=case,
                beneficiary=relationship,
            ).exists()
        )

    # -------------------------------------------------------------------------
    # Phase 3: Service authorization and object-level access audit
    # -------------------------------------------------------------------------

    def _make_post_death_case(self, initiator=None, lawyer=None):
        case = VerificationCase.objects.create(
            initiator=initiator or self.beneficiary,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.OPEN,
            assigned_lawyer=lawyer or self.lawyer,
            submitted_at=timezone.now(),
        )
        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE)
        return case

    def _make_pre_death_case(self, lawyer=None):
        return VerificationCase.objects.create(
            initiator=self.owner,
            will=self.finalized_will,
            case_type=VerificationCase.CaseType.PRE_DEATH_REVIEW,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.OPEN,
            assigned_lawyer=lawyer or self.lawyer,
        )

    def _evidence_on(self, case, evidence_type=CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
                     uploaded_by=None, filename='evidence.pdf', sufficiency_flag=False):
        return CaseEvidence.objects.create(
            case=case,
            uploaded_by=uploaded_by or case.initiator,
            evidence_type=evidence_type,
            original_filename=filename,
            storage_key=uuid.uuid4().hex * 2 + '.pdf',
            media_type='application/pdf',
            file_size=1024,
            checksum_sha256='d' * 64,
            sufficiency_flag=False,
        )

    def test_unrelated_user_cannot_set_sufficiency_on_another_case(self):
        case = self._make_post_death_case(initiator=self.owner)
        evidence = self._evidence_on(case)
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(
            reverse('verification:case-evidence-sufficiency', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk}),
            {'sufficiency_flag': True},
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        evidence.refresh_from_db()
        self.assertFalse(evidence.sufficiency_flag)

    def test_non_assigned_lawyer_cannot_set_sufficiency(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        evidence = self._evidence_on(case)
        self.client.force_authenticate(self.other_lawyer)
        res = self.client.post(
            reverse('verification:case-evidence-sufficiency', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk}),
            {'sufficiency_flag': True},
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_beneficiary_cannot_begin_review_or_record_decision_on_case(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        self.client.force_authenticate(self.beneficiary)
        review = self.client.post(reverse('verification:case-begin-review', kwargs={'pk': case.pk}))
        decision = self.client.post(
            reverse('verification:case-decision', kwargs={'pk': case.pk}),
            {'decision': VerificationCase.Status.APPROVED},
        )
        self.assertEqual(review.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(decision.status_code, status.HTTP_403_FORBIDDEN)

    def test_inactive_assigned_lawyer_cannot_perform_review_actions(self):
        suspended_lawyer = self.create_user('suspended-lawyer@example.com', role=User.Role.LAWYER_VERIFIER,
                                            account_status=User.AccountStatus.SUSPENDED)
        case = self._make_post_death_case(initiator=self.owner, lawyer=suspended_lawyer)
        self.client.force_authenticate(suspended_lawyer)
        review = self.client.post(reverse('verification:case-begin-review', kwargs={'pk': case.pk}))
        information = self.client.post(
            reverse('verification:case-request-information', kwargs={'pk': case.pk}),
            {'notes': 'needs more'},
        )
        decision = self.client.post(
            reverse('verification:case-decision', kwargs={'pk': case.pk}),
            {'decision': VerificationCase.Status.APPROVED},
        )
        assess = self.client.post(
            reverse('verification:case-assess-eligibility', kwargs={'pk': case.pk}),
            {'is_eligible': True},
        )
        self.assertEqual(review.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(information.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(decision.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(assess.status_code, status.HTTP_403_FORBIDDEN)

    def test_cross_case_disclosure_authorize_and_revoke_blocked_for_unrelated_user(self):
        pre_case = self._make_pre_death_case(lawyer=self.lawyer)
        # Only the will owner (self.owner) may authorize/revoke; unrelated user is blocked.
        self.client.force_authenticate(self.unrelated)
        upload = make_test_file('will_copy.pdf')
        auth = self.client.post(
            reverse('verification:case-authorize-disclosure', kwargs={'pk': pre_case.pk}),
            {'file': upload}, format='multipart',
        )
        revoke = self.client.post(reverse('verification:case-revoke-disclosure', kwargs={'pk': pre_case.pk}))
        download = self.client.get(reverse('verification:case-disclosure-download', kwargs={'pk': pre_case.pk}))
        self.assertEqual(auth.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(revoke.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(download.status_code, status.HTTP_403_FORBIDDEN)

    def test_unrelated_user_cannot_upload_evidence_to_another_case(self):
        case = self._make_post_death_case(initiator=self.owner)
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(
            reverse('verification:case-evidence', kwargs={'pk': case.pk}),
            {
                'evidence_type': CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
                'file': make_test_file('evidence.pdf'),
            },
            format='multipart',
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_assigned_lawyer_can_download_evidence_design_confirmed(self):
        # Intended behavior per module5-plan.md (CanViewCase): the assigned lawyer may download evidence
        # when an active disclosure authorization exists for a pre-death case.
        pre_case = self._make_pre_death_case(lawyer=self.lawyer)

        # Authorize disclosure (owner only)
        self.client.force_authenticate(self.owner)
        upload = make_test_file('will_copy.pdf')
        self.client.post(
            reverse('verification:case-authorize-disclosure', kwargs={'pk': pre_case.pk}),
            {'file': upload}, format='multipart',
        )

        # Upload real evidence through the API so the file exists in private storage.
        self.client.force_authenticate(self.owner)
        ev_res = self.client.post(
            reverse('verification:case-evidence', kwargs={'pk': pre_case.pk}),
            {
                'evidence_type': CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
                'file': make_test_file('evidence.pdf'),
            },
            format='multipart',
        )
        self.assertEqual(ev_res.status_code, status.HTTP_201_CREATED)
        evidence_id = ev_res.data['data']['id']

        # Assigned lawyer downloads evidence: expect 200 (disclosure active).
        self.client.force_authenticate(self.lawyer)
        res = self.client.get(reverse('verification:case-evidence-download', kwargs={'pk': pre_case.pk, 'evidence_pk': evidence_id}))
        try:
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        finally:
            if hasattr(res, 'streaming_content'):
                _ = b''.join(res.streaming_content)
            res.close()

    # -------------------------------------------------------------------------
    # Phase 4: Audit event integrity and evidence-sufficiency auditing
    # -------------------------------------------------------------------------

    def _audit_events_for(self, event_type):
        return AuditEvent.objects.filter(event_type=event_type)

    def test_begin_review_records_review_begun_event_not_assigned_event(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        self.client.force_authenticate(self.lawyer)
        res = self.client.post(reverse('verification:case-begin-review', kwargs={'pk': case.pk}))
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        self.assertEqual(self._audit_events_for(AuditEvent.EventType.VERIFICATION_REVIEW_BEGUN).count(), 1)
        self.assertEqual(self._audit_events_for(AuditEvent.EventType.VERIFICATION_CASE_ASSIGNED).count(), 0)

        event = self._audit_events_for(AuditEvent.EventType.VERIFICATION_REVIEW_BEGUN).get()
        self.assertEqual(event.actor, self.lawyer)
        self.assertEqual(event.target_user, case.initiator)

    def test_request_information_records_information_requested_event_not_decision_event(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        self.client.force_authenticate(self.lawyer)
        res = self.client.post(
            reverse('verification:case-request-information', kwargs={'pk': case.pk}),
            {'notes': 'Please provide the death certificate.'},
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        self.assertEqual(self._audit_events_for(AuditEvent.EventType.VERIFICATION_INFORMATION_REQUESTED).count(), 1)
        self.assertEqual(self._audit_events_for(AuditEvent.EventType.VERIFICATION_DECISION_RECORDED).count(), 0)

        event = self._audit_events_for(AuditEvent.EventType.VERIFICATION_INFORMATION_REQUESTED).get()
        self.assertEqual(event.actor, self.lawyer)
        self.assertEqual(event.target_user, case.initiator)

    def test_failed_review_action_creates_no_misleading_success_event(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        before = AuditEvent.objects.count()
        # Non-assigned lawyer cannot begin review.
        self.client.force_authenticate(self.other_lawyer)
        res = self.client.post(reverse('verification:case-begin-review', kwargs={'pk': case.pk}))
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(AuditEvent.objects.count(), before + 1)
        self.assertTrue(AuditEvent.objects.filter(
            event_type=AuditEvent.EventType.SECURITY_ALERT,
            details__event='assigned_lawyer_action_denied',
            details__case_id=case.pk,
        ).exists())
        self.assertEqual(self._audit_events_for(AuditEvent.EventType.VERIFICATION_REVIEW_BEGUN).count(), 0)

    def test_sufficiency_change_records_sufficiency_changed_event_with_old_and_new_values(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        evidence = self._evidence_on(case, sufficiency_flag=False)
        self.client.force_authenticate(self.lawyer)
        res = self.client.post(
            reverse('verification:case-evidence-sufficiency', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk}),
            {'sufficiency_flag': True},
        )
        self.assertEqual(res.status_code, status.HTTP_200_OK)

        events = self._audit_events_for(AuditEvent.EventType.VERIFICATION_EVIDENCE_SUFFICIENCY_CHANGED)
        self.assertEqual(events.count(), 1)
        event = events.get()
        self.assertEqual(event.actor, self.lawyer)
        self.assertEqual(event.target_user, case.initiator)
        self.assertEqual(event.details.get('case_id'), case.pk)
        self.assertEqual(event.details.get('evidence_id'), evidence.pk)
        self.assertEqual(event.details.get('old_sufficiency'), False)
        self.assertEqual(event.details.get('new_sufficiency'), True)

    def test_sufficiency_change_event_contains_no_sensitive_data(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        evidence = self._evidence_on(case, sufficiency_flag=False)
        self.client.force_authenticate(self.lawyer)
        self.client.post(
            reverse('verification:case-evidence-sufficiency', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk}),
            {'sufficiency_flag': True},
        )
        event = self._audit_events_for(AuditEvent.EventType.VERIFICATION_EVIDENCE_SUFFICIENCY_CHANGED).get()
        details_str = str(event.details)
        self.assertNotIn('storage_key', details_str)
        self.assertNotIn(evidence.original_filename, details_str)
        self.assertNotIn('content', details_str)
        self.assertNotIn('will', details_str)
        self.assertNotIn('password', details_str)

    def test_unauthorized_sufficiency_change_creates_no_success_audit_event(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        evidence = self._evidence_on(case, sufficiency_flag=False)
        before = AuditEvent.objects.count()
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(
            reverse('verification:case-evidence-sufficiency', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk}),
            {'sufficiency_flag': True},
        )
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(AuditEvent.objects.count(), before)
        self.assertEqual(self._audit_events_for(AuditEvent.EventType.VERIFICATION_EVIDENCE_SUFFICIENCY_CHANGED).count(), 0)
        evidence.refresh_from_db()
        self.assertFalse(evidence.sufficiency_flag)

    def test_idempotent_sufficiency_change_does_not_create_misleading_audit_history(self):
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        evidence = self._evidence_on(case, sufficiency_flag=False)
        self.client.force_authenticate(self.lawyer)
        # First change: False -> True
        self.client.post(
            reverse('verification:case-evidence-sufficiency', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk}),
            {'sufficiency_flag': True},
        )
        # Repeat with the same value: no value change, so no new event.
        self.client.post(
            reverse('verification:case-evidence-sufficiency', kwargs={'pk': case.pk, 'evidence_pk': evidence.pk}),
            {'sufficiency_flag': True},
        )
        self.assertEqual(self._audit_events_for(AuditEvent.EventType.VERIFICATION_EVIDENCE_SUFFICIENCY_CHANGED).count(), 1)

    # -------------------------------------------------------------------------
    # Phase 5: Final state-machine and IDOR regression tests
    # -------------------------------------------------------------------------

    def _make_executor_case(self, initiator=None, lawyer=None, will=None,
                            status=VerificationCase.Status.INFORMATION_REQUIRED,
                            basis='Named executor in test will clause 4.'):
        case = VerificationCase.objects.create(
            initiator=initiator or self.unrelated,
            will=will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            status=status,
            assigned_lawyer=lawyer or self.lawyer,
            claimed_executor_basis=basis,
        )
        self._evidence_on(case, evidence_type=CaseEvidence.EvidenceType.IDENTITY_DOCUMENT)
        return case

    def _resubmit(self, case, actor):
        self.client.force_authenticate(actor)
        return self.client.post(
            reverse('verification:case-resubmit', kwargs={'pk': case.pk}),
        )

    # ---- Section 1: Executor resubmission state coverage ----

    def test_executor_resubmission_without_assessment_returns_to_pending_eligibility(self):
        # CLAIMED_EXECUTOR case in INFORMATION_REQUIRED, no eligibility assessment yet.
        case = self._make_executor_case()
        self.assertFalse(EligibilityAssessment.objects.filter(case=case).exists())
        res = self._resubmit(case, self.unrelated)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.PENDING_ELIGIBILITY)

    def test_executor_resubmission_with_assessment_transitions_to_open(self):
        # CLAIMED_EXECUTOR case with an existing eligibility assessment -> OPEN.
        case = self._make_executor_case()
        EligibilityAssessment.objects.create(case=case, assessed_by=self.lawyer,
                                             is_eligible=True, notes='Letters of administration verified.')
        res = self._resubmit(case, self.unrelated)
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.OPEN)
        self.assertTrue(EligibilityAssessment.objects.filter(case=case).exists())

    def test_executor_resubmission_enforces_initiator_only(self):
        case = self._make_executor_case(initiator=self.unrelated)
        before = AuditEvent.objects.count()
        res = self._resubmit(case, self.owner)  # owner is not the initiator
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.INFORMATION_REQUIRED)
        self.assertEqual(AuditEvent.objects.count(), before)

    def test_executor_resubmission_blocked_when_not_awaiting_information(self):
        case = self._make_executor_case(status=VerificationCase.Status.OPEN)
        res = self._resubmit(case, self.unrelated)
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.OPEN)

    def test_executor_resubmission_terminal_case_rejected(self):
        # Terminal cases cannot be resubmitted (state machine prohibits INFORMATION_REQUIRED
        # target from a terminal source).
        case = self._make_executor_case(status=VerificationCase.Status.APPROVED)
        before = AuditEvent.objects.count()
        res = self._resubmit(case, self.unrelated)
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.APPROVED)
        self.assertEqual(AuditEvent.objects.count(), before)

    # ---- Section 2: Invalid state transitions ----

    def test_approved_to_open_transition_rejected_with_history_unchanged(self):
        case = self._create_approved_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        before_history = CaseStatusHistory.objects.count()
        before_events = AuditEvent.objects.count()
        with self.assertRaises(ValidationError):
            transition_case_status(case, VerificationCase.Status.OPEN, actor=self.lawyer,
                                   notes='Attempted reopening.')
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.APPROVED)
        self.assertEqual(CaseStatusHistory.objects.count(), before_history)
        self.assertEqual(AuditEvent.objects.count(), before_events)

    def test_open_to_approved_without_review_workflow_rejected(self):
        # OPEN -> APPROVED bypasses UNDER_REVIEW and is not a permitted target.
        case = self._make_post_death_case(initiator=self.owner, lawyer=self.lawyer)  # OPEN
        self.client.force_authenticate(self.lawyer)
        res = self.client.post(reverse('verification:case-decision', kwargs={'pk': case.pk}),
                               {'decision': VerificationCase.Status.APPROVED,
                                'notes': 'Direct approval without review.'})
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.OPEN)

    def test_second_decision_after_terminal_decision_rejected(self):
        # An already-terminal APPROVED case cannot receive another decision.
        case = self._create_approved_post_death_case(initiator=self.owner, lawyer=self.lawyer)
        before_history = CaseStatusHistory.objects.count()
        before_events = AuditEvent.objects.count()
        self.client.force_authenticate(self.lawyer)
        res = self.client.post(reverse('verification:case-decision', kwargs={'pk': case.pk}),
                               {'decision': VerificationCase.Status.REJECTED,
                                'notes': 'Second decision after approval.'})
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.APPROVED)
        self.assertEqual(CaseStatusHistory.objects.count(), before_history)
        self.assertEqual(AuditEvent.objects.count(), before_events)

    def test_rejected_to_open_transition_rejected(self):
        case = VerificationCase.objects.create(
            initiator=self.owner, will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            status=VerificationCase.Status.REJECTED,
            assigned_lawyer=self.lawyer,
        )
        before_history = CaseStatusHistory.objects.count()
        before_events = AuditEvent.objects.count()
        with self.assertRaises(ValidationError):
            transition_case_status(case, VerificationCase.Status.OPEN, actor=self.lawyer,
                                   notes='Reopening rejected case.')
        case.refresh_from_db()
        self.assertEqual(case.status, VerificationCase.Status.REJECTED)
        self.assertEqual(CaseStatusHistory.objects.count(), before_history)
        self.assertEqual(AuditEvent.objects.count(), before_events)

    # ---- Section 3: linked_prior_case tampering ----

    def test_valid_linked_prior_case_from_same_initiator_still_works(self):
        # Duplicate executor-claim policy for null-will cases remains deferred;
        # a same-initiator prior-case link is accepted.
        prior = VerificationCase.objects.create(
            initiator=self.unrelated, will=None,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            status=VerificationCase.Status.REJECTED,
            claimed_executor_basis='Prior claim basis.',
        )
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'claimed_executor_basis': 'New claim basis.',
            'linked_prior_case': prior.pk,
        })
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res.data['data']['linked_prior_case'], prior.pk)

    def test_unauthorized_linked_prior_case_is_rejected(self):
        # USER A owns a case; USER B (unrelated) attempts to cite USER A's case PK
        # as linked_prior_case on a new CLAIMED_EXECUTOR case (will=None, so no
        # will-based scoping applies). Current implementation has no authorization
        # check on linked_prior_case, so this exposes an IDOR.
        prior = VerificationCase.objects.create(
            initiator=self.owner, will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.REJECTED,
            assigned_lawyer=self.lawyer,
        )
        before_cases = VerificationCase.objects.count()
        before_events = AuditEvent.objects.count()
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'claimed_executor_basis': 'Tampered link attempt.',
            'linked_prior_case': prior.pk,
        })
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(VerificationCase.objects.count(), before_cases)
        self.assertEqual(AuditEvent.objects.count(), before_events)
        # Anti-enumeration: the error body must not disclose that the referenced
        # case exists, nor reveal its initiator, will, or case type.
        body = str(res.data).lower()
        self.assertNotIn(str(prior.pk), body)
        self.assertNotIn(self.owner.email, body)
        self.assertNotIn(self.finalized_will.title.lower(), body)
        self.assertNotIn('pre_death_review', body)

    def test_nonexistent_linked_prior_case_is_rejected_without_disclosure(self):
        # A PK that does not exist at all must also be rejected with the same
        # generic error, so probing for arbitrary case IDs is not informative.
        before_cases = VerificationCase.objects.count()
        before_events = AuditEvent.objects.count()
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'claimed_executor_basis': 'Nonexistent prior case.',
            'linked_prior_case': 999999,
        })
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(VerificationCase.objects.count(), before_cases)
        self.assertEqual(AuditEvent.objects.count(), before_events)

    def test_linked_prior_case_cannot_cross_unrelated_will(self):
        # Even when the caller IS the prior case's initiator, the new case must
        # not be allowed to link across an unrelated will if the established
        # workflow ties the link to the same applicant. Here the prior case is
        # on the owner's will and the new case is claimed-executor with a
        # different will; the link is rejected because the caller is not the
        # prior case's initiator.
        prior = VerificationCase.objects.create(
            initiator=self.owner, will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.REJECTED,
            assigned_lawyer=self.lawyer,
        )
        before_cases = VerificationCase.objects.count()
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'will': self.finalized_will.pk,
            'claimed_executor_basis': 'Cross-will link attempt.',
            'linked_prior_case': prior.pk,
        })
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(VerificationCase.objects.count(), before_cases)

    def test_service_layer_enforcement_cannot_bypass_serializer(self):
        # The service entry point is reachable directly; it must enforce the
        # same authorization rule so no other code path can create the link.
        prior = VerificationCase.objects.create(
            initiator=self.owner, will=self.finalized_will,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            status=VerificationCase.Status.REJECTED,
            assigned_lawyer=self.lawyer,
        )
        before_cases = VerificationCase.objects.count()
        before_events = AuditEvent.objects.count()
        with self.assertRaises(ValidationError):
            create_case(
                initiator=self.unrelated,
                will=None,
                case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
                submission_type=VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
                claimed_executor_basis='Direct service bypass attempt.',
                linked_prior_case=prior,
            )
        self.assertEqual(VerificationCase.objects.count(), before_cases)
        self.assertEqual(AuditEvent.objects.count(), before_events)

    def test_same_initiator_link_with_null_will_remains_supported(self):
        # The established null-will claimed-executor retry workflow (deferred
        # duplicate policy) must continue to link a prior case the caller owns.
        prior = VerificationCase.objects.create(
            initiator=self.unrelated, will=None,
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            status=VerificationCase.Status.REJECTED,
            claimed_executor_basis='Prior claim basis.',
        )
        self.client.force_authenticate(self.unrelated)
        res = self.client.post(reverse('verification:case-list'), {
            'case_type': VerificationCase.CaseType.POST_DEATH_VERIFY,
            'submission_type': VerificationCase.SubmissionType.CLAIMED_EXECUTOR,
            'claimed_executor_basis': 'New claim basis.',
            'linked_prior_case': prior.pk,
        })
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res.data['data']['linked_prior_case'], prior.pk)

    # ---- Section 4: Safe query optimization ----

    def test_resubmission_prefetch_avoids_extra_eligibility_assessment_query(self):
        case = self._make_executor_case()
        EligibilityAssessment.objects.create(case=case, assessed_by=self.lawyer,
                                             is_eligible=True, notes='ok')
        # Without prefetch, `hasattr(case, 'eligibility_assessment')` issues a query.
        case_plain = VerificationCase.objects.get(pk=case.pk)
        with self.assertNumQueries(1):
            hasattr(case_plain, 'eligibility_assessment')
        # With select_related('eligibility_assessment'), no extra query is issued.
        case_prefetched = VerificationCase.objects.select_related(
            'eligibility_assessment').get(pk=case.pk)
        with self.assertNumQueries(0):
            hasattr(case_prefetched, 'eligibility_assessment')
