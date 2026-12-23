"""La organización y el proyecto por defecto existen desde el principio (ADR-14)."""

from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def create(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    organization = apps.get_model("tenancy", "Organization").objects.create(
        name="Principal", slug="default", is_default=True
    )
    apps.get_model("tenancy", "Project").objects.create(
        organization=organization, name="Principal", slug="default", is_default=True
    )


class Migration(migrations.Migration):
    dependencies = [("tenancy", "0001_initial")]
    operations = [migrations.RunPython(create, migrations.RunPython.noop)]
