from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('accounts', '0062_estimator_head_role')]

    operations = [
        migrations.AddField(
            model_name='user',
            name='last_seen_at',
            field=models.DateTimeField(blank=True, db_index=True, editable=False, null=True, verbose_name='Последняя активность'),
        ),
    ]
