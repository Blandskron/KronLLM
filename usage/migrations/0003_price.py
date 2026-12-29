import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0008_price"),
        ("usage", "0002_attempts"),
    ]

    operations = [
        migrations.AddField(
            model_name="requestrecord",
            name="cost",
            field=models.BigIntegerField(null=True, verbose_name="costo"),
        ),
        migrations.AddField(
            model_name="requestrecord",
            name="cost_source",
            field=models.CharField(
                choices=[("calculated", "calculado"), ("unknown", "desconocido")],
                default="unknown",
                max_length=16,
                verbose_name="origen del costo",
            ),
        ),
        migrations.AddField(
            model_name="requestrecord",
            name="price",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="requests",
                to="catalog.priceversion",
            ),
        ),
    ]
