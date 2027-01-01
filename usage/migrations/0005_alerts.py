import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenancy", "0002_default"),
        ("usage", "0004_budgets"),
    ]

    operations = [
        migrations.AddField(
            model_name="budget",
            name="alerts",
            field=models.JSONField(default=list, verbose_name="avisos"),
        ),
        migrations.CreateModel(
            name="BudgetAlert",
            fields=[
                ("id", models.BigAutoField(primary_key=True, serialize=False)),
                ("period_start", models.DateField(verbose_name="mes")),
                ("threshold", models.PositiveSmallIntegerField(verbose_name="umbral")),
                ("spent", models.BigIntegerField(verbose_name="gastado")),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="creado"),
                ),
                (
                    "next_at",
                    models.DateTimeField(db_index=True, verbose_name="siguiente intento"),
                ),
                (
                    "attempts",
                    models.PositiveSmallIntegerField(default=0, verbose_name="intentos"),
                ),
                ("sent_at", models.DateTimeField(null=True, verbose_name="enviado")),
                (
                    "budget",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="+",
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
                "verbose_name": "aviso de consumo",
                "verbose_name_plural": "avisos de consumo",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("budget", "period_start", "threshold"),
                        name="alert_once_per_threshold",
                    )
                ],
            },
        ),
    ]
