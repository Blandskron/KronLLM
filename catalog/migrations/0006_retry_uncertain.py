from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("catalog", "0005_drop_single")]

    operations = [
        migrations.AddField(
            model_name="revision",
            name="retry_uncertain",
            field=models.BooleanField(default=False, verbose_name="repite lo dudoso"),
        ),
    ]
