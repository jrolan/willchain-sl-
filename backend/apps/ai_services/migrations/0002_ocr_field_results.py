from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('ai_services', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='deathcertificateocrrecord',
            name='field_results',
            field=models.JSONField(
                blank=True,
                default=dict,
                help_text='Per-field value, extraction status, confidence, and source reference.',
            ),
        ),
        migrations.AlterField(
            model_name='deathcertificateocrrecord',
            name='model_id',
            field=models.CharField(
                default='prebuilt-layout',
                help_text='Provider model identifier used for analysis.',
                max_length=128,
            ),
        ),
    ]
