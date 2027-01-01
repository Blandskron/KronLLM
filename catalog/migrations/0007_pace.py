from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0006_retry_uncertain")]

    operations = [
        migrations.AddField(
            model_name="destination",
            name="per_minute",
            field=models.PositiveIntegerField(null=True, verbose_name="por minuto"),
        ),
        migrations.AddField(
            model_name="destination",
            name="at_once",
            field=models.PositiveIntegerField(null=True, verbose_name="a la vez"),
        ),
    ]
