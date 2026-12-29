import uuid

import django.db.models.deletion
from django.db import migrations, models


def to_revisions(apps, schema_editor):  # type: ignore[no-untyped-def]
    """Cada alias pasa a su revisión 1, con su único destino de siempre."""
    Alias = apps.get_model("catalog", "Alias")
    Revision = apps.get_model("catalog", "Revision")
    Destination = apps.get_model("catalog", "Destination")
    for alias in Alias.objects.all():
        revision = Revision.objects.create(
            organization_id=alias.organization_id, alias=alias, number=1
        )
        Destination.objects.create(
            organization_id=alias.organization_id,
            revision=revision,
            provider_id=alias.provider_id,
            model=alias.model,
            capabilities=alias.capabilities,
        )


def to_single(apps, schema_editor):  # type: ignore[no-untyped-def]
    """Volver atrás conserva el primer destino de la revisión en uso."""
    Alias = apps.get_model("catalog", "Alias")
    Destination = apps.get_model("catalog", "Destination")
    for alias in Alias.objects.all():
        first = (
            Destination.objects.filter(revision__alias=alias, revision__number=alias.revision)
            .order_by("priority")
            .first()
        )
        alias.provider_id, alias.model = first.provider_id, first.model
        alias.capabilities = first.capabilities
        alias.save(update_fields=["provider", "model", "capabilities"])


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0003_capabilities"),
        ("tenancy", "0002_default"),
    ]

    operations = [
        migrations.AddField(
            model_name="alias",
            name="revision",
            field=models.PositiveIntegerField(default=1, verbose_name="revisión"),
        ),
        migrations.CreateModel(
            name="Revision",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("number", models.PositiveIntegerField(verbose_name="número")),
                ("allow_external", models.BooleanField(default=False, verbose_name="puede salir")),
                ("created_at", models.DateTimeField(auto_now_add=True, verbose_name="creada")),
                (
                    "alias",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="revisions",
                        to="catalog.alias",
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
            options={"verbose_name": "revisión", "verbose_name_plural": "revisiones"},
        ),
        migrations.CreateModel(
            name="Destination",
            fields=[
                (
                    "id",
                    models.UUIDField(
                        default=uuid.uuid4, editable=False, primary_key=True, serialize=False
                    ),
                ),
                ("model", models.CharField(max_length=200, verbose_name="modelo")),
                ("priority", models.PositiveSmallIntegerField(default=1, verbose_name="prioridad")),
                ("weight", models.PositiveSmallIntegerField(default=1, verbose_name="peso")),
                (
                    "capabilities",
                    models.JSONField(blank=True, default=dict, verbose_name="capacidades"),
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
                    "provider",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="destinations",
                        to="catalog.provider",
                    ),
                ),
                (
                    "revision",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="destinations",
                        to="catalog.revision",
                    ),
                ),
            ],
            options={"verbose_name": "destino", "verbose_name_plural": "destinos"},
        ),
        migrations.AddConstraint(
            model_name="revision",
            constraint=models.UniqueConstraint(
                fields=("alias", "number"), name="revision_unique_number"
            ),
        ),
        migrations.AddConstraint(
            model_name="destination",
            constraint=models.UniqueConstraint(
                fields=("revision", "provider", "model"), name="destination_unique_target"
            ),
        ),
        migrations.AddConstraint(
            model_name="destination",
            constraint=models.CheckConstraint(
                condition=models.Q(("priority__gte", 1)), name="destination_priority"
            ),
        ),
        migrations.AddConstraint(
            model_name="destination",
            constraint=models.CheckConstraint(
                condition=models.Q(("weight__gte", 1)), name="destination_weight"
            ),
        ),
        # Las columnas viejas se quitan en 0005: en PostgreSQL, cambiar una tabla en la misma
        # transacción que llenó otras que la apuntan puede fallar.
        migrations.RunPython(to_revisions, to_single),
    ]
