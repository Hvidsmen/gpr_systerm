from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('works', '0019_dispatcher_work_items')]

    operations = [
        migrations.AddField(
            model_name='complexobject',
            name='is_archived',
            field=models.BooleanField(db_index=True, default=False, verbose_name='В архиве'),
        ),
        migrations.AddField(
            model_name='projectwork',
            name='is_archived',
            field=models.BooleanField(db_index=True, default=False, verbose_name='В архиве'),
        ),
        migrations.AddField(
            model_name='projectworkitem',
            name='is_archived',
            field=models.BooleanField(db_index=True, default=False, verbose_name='В архиве'),
        ),
    ]
