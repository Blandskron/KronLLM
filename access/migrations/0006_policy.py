import django.db.models.deletion
import uuid
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0005_membership"),
        ("tenancy", "0002_default"),
    ]

    operations = [
        migrations.CreateModel(
            name="Policy",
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
                (
                    "allowed",
                    models.JSONField(null=True, verbose_name="modelos permitidos"),
                ),
                (
                    "local_only",
                    models.BooleanField(default=False, verbose_name="solo local"),
                ),
                (
                    "max_output_tokens",
                    models.PositiveIntegerField(null=True, verbose_name="salida máxima"),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="creada"),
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
                "verbose_name": "mínimos",
                "verbose_name_plural": "mínimos",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "project"),
                        name="policy_one_per_project",
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(("project", None)),
                        fields=("organization",),
                        name="policy_one_per_organization",
                    ),
                ],
            },
        ),
    ]
