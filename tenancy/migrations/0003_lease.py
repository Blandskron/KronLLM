from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenancy", "0002_default"),
    ]

    operations = [
        migrations.CreateModel(
            name="Lease",
            fields=[
                (
                    "name",
                    models.CharField(
                        max_length=32,
                        primary_key=True,
                        serialize=False,
                        verbose_name="trabajo",
                    ),
                ),
                ("holder", models.CharField(max_length=64, verbose_name="proceso")),
                ("expires_at", models.DateTimeField(verbose_name="caduca")),
            ],
            options={
                "verbose_name": "arrendamiento",
                "verbose_name_plural": "arrendamientos",
            },
        ),
    ]
