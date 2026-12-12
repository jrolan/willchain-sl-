"""
Create and run an isolated SQLite/private-storage harness for Phase 2B recovery tests.

This is test infrastructure only. It creates synthetic verification objects and uses
the real Django OCR management command. It never uses production evidence storage.
"""

import argparse
import hashlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace


def configure(db_path, private_root):
    backend_root = Path(__file__).resolve().parents[5]
    if str(backend_root) not in sys.path:
        sys.path.insert(0, str(backend_root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    os.environ.setdefault("USE_SQLITE", "true")
    os.environ.setdefault("PRIVATE_DOCUMENT_ROOT", str(private_root))

    from django.conf import settings

    settings.DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": str(db_path),
        }
    }
    settings.PRIVATE_DOCUMENT_ROOT = Path(private_root)
    settings.AI_OCR_PROVIDER = "local"

    import django

    django.setup()


def setup_database(db_path, private_root, pdf_path):
    configure(db_path, private_root)
    from django.core.management import call_command
    from django.utils import timezone

    call_command("migrate", interactive=False, verbosity=0)

    from apps.accounts.models import User
    from apps.ai_services.models import DeathCertificateOCRRecord
    from apps.ai_services.services import enqueue_death_certificate_ocr
    from apps.documents.storage import private_document_storage
    from apps.verification.models import (
        CaseEvidence,
        VerificationCase,
    )
    from apps.wills.models import Will

    owner = User.objects.create_user(
        email="isolated-owner@example.test",
        password="Strong-Password-123!",
        first_name="Synthetic",
        last_name="Owner",
        role=User.Role.OWNER,
        account_status=User.AccountStatus.ACTIVE,
        email_verified=True,
    )
    claimant = User.objects.create_user(
        email="isolated-beneficiary@example.test",
        password="Strong-Password-123!",
        first_name="Synthetic",
        last_name="Beneficiary",
        role=User.Role.BENEFICIARY,
        account_status=User.AccountStatus.ACTIVE,
        email_verified=True,
    )
    will = Will.objects.create(
        owner=owner,
        title="Synthetic isolated OCR will",
        status=Will.Status.FINALIZED,
        finalized_at=timezone.now(),
    )
    case = VerificationCase.objects.create(
        case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
        submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
        status=VerificationCase.Status.OPEN,
        will=will,
        initiator=claimant,
    )

    content = pdf_path.read_bytes()
    upload = SimpleNamespace(filename=pdf_path.name, content=content)
    storage_key = private_document_storage.save(upload)
    evidence = CaseEvidence.objects.create(
        case=case,
        uploaded_by=claimant,
        evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
        description="Synthetic isolated OCR worker process fixture",
        original_filename=pdf_path.name,
        storage_key=storage_key,
        media_type="application/pdf",
        file_size=len(content),
        checksum_sha256=hashlib.sha256(content).hexdigest(),
        sufficiency_flag=False,
    )
    record = enqueue_death_certificate_ocr(evidence)
    print(
        f"evidence_id={evidence.pk} "
        f"ocr_record_id={record.pk} "
        f"sha256={evidence.checksum_sha256}"
    )


def status(db_path, private_root):
    configure(db_path, private_root)
    from apps.audit.models import AuditEvent
    from apps.ai_services.models import DeathCertificateOCRRecord, OCRProcessingAttempt
    from apps.documents.storage import private_document_storage

    record = DeathCertificateOCRRecord.objects.select_related("evidence").first()
    if record is None:
        print("record=none")
        return
    evidence = record.evidence
    print(
        f"record_id={record.pk} "
        f"status={record.status} "
        f"attempt_count={record.attempt_count} "
        f"error_code={record.error_code} "
        f"next_retry_at={record.next_retry_at}"
    )
    print(
        f"evidence_hash={evidence.checksum_sha256} "
        f"stored_hash={private_document_storage.checksum(evidence.storage_key)}"
    )
    print(
        "attempts="
        + ",".join(
            f"{attempt.attempt_number}:{attempt.status}:{attempt.error_code}"
            for attempt in OCRProcessingAttempt.objects.filter(record=record)
        )
    )
    print(
        "audit_counts="
        + ",".join(
            f"{event_type}:{AuditEvent.objects.filter(details__ocr_record_id=record.pk, event_type=event_type).count()}"
            for event_type in (
                "OCR_PROCESSING_QUEUED",
                "OCR_PROCESSING_STARTED",
                "OCR_PROCESSING_FAILED",
                "OCR_PROCESSING_COMPLETED",
                "OCR_PROCESSING_RETRY_REQUESTED",
            )
        )
    )


def worker(db_path, private_root, evidence_id):
    configure(db_path, private_root)
    from django.core.management import call_command

    call_command(
        "process_death_certificate_ocr",
        evidence_id=evidence_id,
        batch_size=1,
    )


def recover(db_path, private_root):
    configure(db_path, private_root)
    from apps.ai_services.services import recover_stale_ocr_processing
    from django.utils import timezone

    print(f"recovered={recover_stale_ocr_processing(stale_before=timezone.now())}")


def retry(db_path, private_root):
    configure(db_path, private_root)
    from apps.ai_services.models import DeathCertificateOCRRecord
    from apps.ai_services.services import retry_death_certificate_ocr

    record = DeathCertificateOCRRecord.objects.select_related("evidence").first()
    if record is None:
        print("record=none")
        return
    retried = retry_death_certificate_ocr(
        record,
        actor=record.evidence.uploaded_by,
    )
    print(f"record_id={retried.pk} status={retried.status}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("setup", "worker", "status", "recover", "retry"))
    parser.add_argument("--db", required=True)
    parser.add_argument("--private-root", required=True)
    parser.add_argument("--evidence-id", type=int)
    parser.add_argument("--pdf")
    args = parser.parse_args()

    db_path = Path(args.db).resolve()
    private_root = Path(args.private_root).resolve()
    if args.action == "setup":
        if not args.pdf:
            parser.error("--pdf is required for setup")
        setup_database(db_path, private_root, Path(args.pdf).resolve())
    elif args.action == "worker":
        if not args.evidence_id:
            parser.error("--evidence-id is required for worker")
        worker(db_path, private_root, args.evidence_id)
    elif args.action == "status":
        status(db_path, private_root)
    elif args.action == "recover":
        recover(db_path, private_root)
    elif args.action == "retry":
        retry(db_path, private_root)


if __name__ == "__main__":
    main()
