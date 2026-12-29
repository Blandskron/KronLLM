import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0004_pace"),
        ("tenancy", "0002_default"),
    ]

    operations = [
        migrations.CreateModel(
            name="Membership",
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
                    "role",
                    models.CharField(
                        choices=[
                            ("admin", "admin"),
                            ("developer", "developer"),
                            ("viewer", "viewer"),
                        ],
                        max_length=16,
                        verbose_name="rol",
                    ),
                ),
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
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="memberships",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "rol en la organización",
                "verbose_name_plural": "roles en la organización",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "user"),
                        name="membership_one_per_organization",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("role__in", ["admin", "developer", "viewer"])),
                        name="membership_known_role",
                    ),
                ],
            },
        ),
    ]
