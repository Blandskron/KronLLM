import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0005_membership"),
        ("tenancy", "0002_default"),
        ("usage", "0003_price"),
    ]

    operations = [
        migrations.AlterField(
            model_name="requestrecord",
            name="cost_source",
            field=models.CharField(
                choices=[
                    ("calculated", "calculado"),
                    ("estimated", "estimado"),
                    ("unknown", "desconocido"),
                ],
                default="unknown",
                max_length=16,
                verbose_name="origen del costo",
            ),
        ),
        migrations.CreateModel(
            name="Budget",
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
                ("scope", models.CharField(max_length=64, verbose_name="nivel")),
                ("currency", models.CharField(max_length=3, verbose_name="moneda")),
                ("limit", models.BigIntegerField(verbose_name="límite")),
                ("period_start", models.DateField(verbose_name="desde")),
                ("spent", models.BigIntegerField(default=0, verbose_name="gastado")),
                (
                    "reserved",
                    models.BigIntegerField(default=0, verbose_name="reservado"),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="creado"),
                ),
                (
                    "api_key",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="access.apikey",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="%(class)ss",
                        to="tenancy.organization",
                    ),
                ),
                (
                    "project",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
                        to="tenancy.project",
                    ),
                ),
            ],
            options={
                "verbose_name": "presupuesto",
                "verbose_name_plural": "presupuestos",
            },
        ),
        migrations.CreateModel(
            name="Reservation",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                (
                    "request_id",
                    models.UUIDField(db_index=True, verbose_name="petición"),
                ),
                ("amount", models.BigIntegerField(verbose_name="importe")),
                (
                    "expires_at",
                    models.DateTimeField(db_index=True, verbose_name="caduca"),
                ),
                (
                    "budget",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="reservations",
                        to="usage.budget",
                    ),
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
                "verbose_name": "reserva",
                "verbose_name_plural": "reservas",
            },
        ),
        migrations.AddConstraint(
            model_name="budget",
            constraint=models.UniqueConstraint(
                fields=("organization", "scope", "currency"),
                name="budget_one_per_scope",
            ),
        ),
        migrations.AddConstraint(
            model_name="budget",
            constraint=models.CheckConstraint(
                condition=models.Q(("limit__gte", 0)), name="budget_limit"
            ),
        ),
    ]
