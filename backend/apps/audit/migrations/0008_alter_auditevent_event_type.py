from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('audit', '0007_alter_auditevent_event_type'),
    ]

    operations = [
        migrations.AlterField(
            model_name='auditevent',
            name='event_type',
            field=models.CharField(
                choices=[
                    ('USER_REGISTERED', 'User registered'),
                    ('LOGIN_SUCCESS', 'Login successful'),
                    ('LOGIN_FAILED', 'Login failed'),
                    ('LOGOUT', 'User logged out'),
                    ('PASSWORD_CHANGED', 'Password changed'),
                    ('PASSWORD_RESET_REQUESTED', 'Password reset requested'),
                    ('PASSWORD_RESET_COMPLETED', 'Password reset completed'),
                    ('EMAIL_VERIFIED', 'Email verified'),
                    ('INVITATION_SENT', 'Invitation sent'),
                    ('INVITATION_ACCEPTED', 'Invitation accepted'),
                    ('ACCOUNT_STATUS_CHANGED', 'Account status changed'),
                    ('WILL_CREATED', 'Will created'),
                    ('WILL_ACCESSED', 'Will accessed'),
                    ('WILL_UPDATED', 'Will updated'),
                    ('WILL_FINALIZED', 'Will finalized'),
                    ('WILL_DELETED', 'Will deleted'),
                    ('WILL_ACCESS_DENIED', 'Will access denied'),
                    ('SECURITY_ALERT', 'Security alert'),
                    ('VERIFICATION_CASE_CREATED', 'Verification case created'),
                    ('VERIFICATION_CASE_SUBMITTED', 'Verification case submitted'),
                    ('VERIFICATION_CASE_ASSIGNED', 'Verification case assigned'),
                    ('VERIFICATION_DECISION_RECORDED', 'Verification decision recorded'),
                    ('WILL_DISCLOSURE_AUTHORIZED', 'Will copy disclosure authorised'),
                    ('WILL_DISCLOSURE_REVOKED', 'Will copy disclosure revoked'),
                    ('VERIFICATION_EVIDENCE_UPLOADED', 'Verification evidence uploaded'),
                    ('VERIFICATION_ELIGIBILITY_CHECKED', 'Claimant eligibility checked'),
                    ('VERIFICATION_CASE_RESUBMITTED', 'Verification case resubmitted'),
                    ('VERIFICATION_CASE_WITHDRAWN', 'Verification case withdrawn'),
                    ('VERIFICATION_REVIEW_BEGUN', 'Verification review begun'),
                    ('VERIFICATION_INFORMATION_REQUESTED', 'Verification information requested'),
                    ('VERIFICATION_EVIDENCE_SUFFICIENCY_CHANGED', 'Verification evidence sufficiency changed'),
                    ('VERIFICATION_EVIDENCE_REVIEWED', 'Verification evidence reviewed'),
                    ('BENEFICIARY_ALLOCATION_REVIEWED', 'Beneficiary allocation reviewed'),
                    ('BENEFICIARY_RELEASE_AUTHORIZED', 'Beneficiary release authorized'),
                    ('BENEFICIARY_ALLOCATION_ACCESSED', 'Beneficiary allocation accessed'),
                    ('OCR_PROCESSING_QUEUED', 'OCR processing queued'),
                    ('OCR_PROCESSING_STARTED', 'OCR processing started'),
                    ('OCR_PROCESSING_COMPLETED', 'OCR processing completed'),
                    ('OCR_PROCESSING_FAILED', 'OCR processing failed'),
                    ('OCR_PROCESSING_RETRY_REQUESTED', 'OCR processing retry requested'),
                ],
                db_index=True,
                max_length=64,
            ),
        ),
    ]
