import django.db.models.deletion
import django.db.models.functions.text
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0007_pace"),
        ("tenancy", "0002_default"),
    ]

    operations = [
        migrations.CreateModel(
            name="PriceVersion",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("provider", models.CharField(max_length=63, verbose_name="proveedor")),
                ("model", models.CharField(max_length=200, verbose_name="modelo")),
                ("currency", models.CharField(max_length=3, verbose_name="moneda")),
                ("input", models.PositiveBigIntegerField(verbose_name="entrada")),
                ("output", models.PositiveBigIntegerField(verbose_name="salida")),
                (
                    "cache_read",
                    models.PositiveBigIntegerField(null=True, verbose_name="leídos de caché"),
                ),
                (
                    "cache_write",
                    models.PositiveBigIntegerField(null=True, verbose_name="escritos en caché"),
                ),
                ("source", models.CharField(max_length=500, verbose_name="origen")),
                ("since", models.DateTimeField(verbose_name="vigente desde")),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="creado"),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(class)ss",
                        to="tenancy.organization",
                    ),
                ),
            ],
            options={
                "verbose_name": "precio",
                "verbose_name_plural": "precios",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "provider", "model", "since"),
                        name="price_unique_since",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "currency",
                                django.db.models.functions.text.Upper("currency"),
                            )
                        ),
                        name="price_currency_upper",
                    ),
                ],
            },
        ),
    ]
