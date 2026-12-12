import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('verification', '0005_alter_verificationcase_submission_type'),
    ]

    operations = [
        migrations.CreateModel(
            name='DeathCertificateOCRRecord',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('status', models.CharField(choices=[('PENDING', 'Pending'), ('PROCESSING', 'Processing'), ('COMPLETED', 'Completed'), ('FAILED', 'Failed')], db_index=True, default='PENDING', max_length=32)),
                ('document_sha256', models.CharField(db_index=True, help_text='SHA-256 hash of the evidence file verified before and during OCR processing.', max_length=64)),
                ('attempt_count', models.PositiveIntegerField(default=0, help_text='Number of processing attempts executed.')),
                ('max_attempts', models.PositiveIntegerField(default=3, help_text='Maximum allowed processing attempts before marking as permanent failure.')),
                ('extracted_data', models.JSONField(blank=True, default=dict, help_text='Normalized structured entities extracted from the death certificate.')),
                ('confidence_data', models.JSONField(blank=True, default=dict, help_text='Confidence scores overall and per extracted field.')),
                ('error_code', models.CharField(blank=True, help_text='Machine-readable error classification code.', max_length=64)),
                ('error_message', models.TextField(blank=True, help_text='Sanitized error description (scrubbed of any credentials or secrets).')),
                ('provider', models.CharField(default='disabled', help_text='Document intelligence provider used for analysis.', max_length=64)),
                ('model_id', models.CharField(blank=True, help_text='Provider model identifier used for analysis.', max_length=128)),
                ('raw_metadata', models.JSONField(blank=True, default=dict, help_text='Non-sensitive metadata such as page count, format, and layout metrics.')),
                ('started_at', models.DateTimeField(blank=True, help_text='Timestamp when the most recent processing attempt began.', null=True)),
                ('completed_at', models.DateTimeField(blank=True, help_text='Timestamp when processing succeeded or finally failed.', null=True)),
                ('next_retry_at', models.DateTimeField(blank=True, db_index=True, help_text='Earliest timestamp for automatic retry processing.', null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('case', models.ForeignKey(help_text='Associated post-death verification case.', on_delete=django.db.models.deletion.CASCADE, related_name='death_certificate_ocr_records', to='verification.verificationcase')),
                ('evidence', models.OneToOneField(help_text='The death certificate evidence file analyzed by OCR.', on_delete=django.db.models.deletion.CASCADE, related_name='ocr_record', to='verification.caseevidence')),
            ],
            options={
                'ordering': ('-created_at',),
            },
        ),
        migrations.CreateModel(
            name='OCRProcessingAttempt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('attempt_number', models.PositiveIntegerField()),
                ('status', models.CharField(max_length=32)),
                ('started_at', models.DateTimeField()),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('duration_seconds', models.FloatField(blank=True, null=True)),
                ('error_code', models.CharField(blank=True, max_length=64)),
                ('error_message', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('record', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='attempts', to='ai_services.deathcertificateocrrecord')),
            ],
            options={
                'ordering': ('record', 'attempt_number'),
            },
        ),
        migrations.AddIndex(
            model_name='deathcertificateocrrecord',
            index=models.Index(fields=['status', 'next_retry_at'], name='ocr_status_retry_idx'),
        ),
        migrations.AddIndex(
            model_name='deathcertificateocrrecord',
            index=models.Index(fields=['case', 'status'], name='ocr_case_status_idx'),
        ),
        migrations.AddConstraint(
            model_name='ocrprocessingattempt',
            constraint=models.UniqueConstraint(fields=('record', 'attempt_number'), name='unique_ocr_attempt_per_record'),
        ),
    ]
