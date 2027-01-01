import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("access", "0006_policy"),
    ]

    operations = [
        migrations.CreateModel(
            name="AdminToken",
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
                ("name", models.CharField(max_length=63, verbose_name="para qué")),
                (
                    "identifier",
                    models.CharField(
                        editable=False,
                        max_length=12,
                        unique=True,
                        verbose_name="identificador",
                    ),
                ),
                ("hash", models.CharField(editable=False, max_length=64)),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="creado"),
                ),
                ("expires_at", models.DateTimeField(verbose_name="caduca")),
                (
                    "revoked_at",
                    models.DateTimeField(editable=False, null=True, verbose_name="revocado"),
                ),
                (
                    "used_at",
                    models.DateTimeField(editable=False, null=True, verbose_name="usado"),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="admin_tokens",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "token de administración",
                "verbose_name_plural": "tokens de administración",
            },
        ),
    ]
