from django.urls import path

from .views import (
    AdminBlockchainRecordsAPIView,
    CaseBeneficiaryReleasePreparationAPIView,
    CaseBeneficiaryReleaseRevocationAPIView,
    CaseBeneficiaryReleaseSubmissionAPIView,
    CaseWorkflowApprovalAPIView,
    CaseWorkflowStatusAPIView,
    WillWorkflowRegistrationAPIView,
    WitnessWorkflowConfirmationAPIView,
    WorkflowAdminPauseAPIView,
    WorkflowAdminReleaseRevocationAPIView,
)

app_name = 'workflow'

urlpatterns = [
    path('admin/blockchain-records/', AdminBlockchainRecordsAPIView.as_view(), name='admin-blockchain-records'),
    path('wills/<int:will_pk>/registration/', WillWorkflowRegistrationAPIView.as_view(), name='will-registration'),
    path('cases/<int:case_pk>/approval/', CaseWorkflowApprovalAPIView.as_view(), name='case-approval'),
    path(
        'cases/<int:case_pk>/status/',
        CaseWorkflowStatusAPIView.as_view(),
        name='case-status',
    ),
    path(
        'cases/<int:case_pk>/releases/prepare/',
        CaseBeneficiaryReleasePreparationAPIView.as_view(),
        name='release-prepare',
    ),
    path(
        'cases/<int:case_pk>/releases/<int:beneficiary_pk>/',
        CaseBeneficiaryReleaseSubmissionAPIView.as_view(),
        name='release-submit',
    ),
    path(
        'cases/<int:case_pk>/releases/<int:beneficiary_pk>/revoke/',
        CaseBeneficiaryReleaseRevocationAPIView.as_view(),
        name='release-revoke',
    ),
    path(
        'witness-confirmations/<int:confirmation_pk>/',
        WitnessWorkflowConfirmationAPIView.as_view(),
        name='witness-confirmation',
    ),
    path('admin/pause/', WorkflowAdminPauseAPIView.as_view(), name='admin-pause'),
    path(
        'admin/releases/<int:release_workflow_pk>/revoke/',
        WorkflowAdminReleaseRevocationAPIView.as_view(),
        name='admin-release-revoke',
    ),
]
