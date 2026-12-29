from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("access", "0003_boundary")]

    operations = [
        migrations.AddField(
            model_name="apikey",
            name="per_minute",
            field=models.PositiveIntegerField(null=True, verbose_name="por minuto"),
        ),
        migrations.AddField(
            model_name="apikey",
            name="at_once",
            field=models.PositiveIntegerField(null=True, verbose_name="a la vez"),
        ),
    ]
