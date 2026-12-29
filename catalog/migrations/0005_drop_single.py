from django.db import migrations


class Migration(migrations.Migration):
    """Lo que 0004 copió a la revisión 1 de cada alias."""

    dependencies = [("catalog", "0004_destinations")]

    operations = [
        migrations.RemoveField(model_name="alias", name="capabilities"),
        migrations.RemoveField(model_name="alias", name="model"),
        migrations.RemoveField(model_name="alias", name="provider"),
    ]
