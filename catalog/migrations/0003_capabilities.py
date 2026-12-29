from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0002_boundary")]

    operations = [
        migrations.AddField(
            model_name="alias",
            name="capabilities",
            field=models.JSONField(blank=True, default=dict, verbose_name="capacidades"),
        ),
    ]
