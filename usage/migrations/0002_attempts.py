from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("usage", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="requestrecord",
            name="attempts",
            field=models.PositiveSmallIntegerField(null=True, verbose_name="intentos"),
        ),
    ]
