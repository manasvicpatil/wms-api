"""Create the fixed 5x5 floor and the single shuttle.

These are structural data (not demo data), so they exist after `migrate`
alone. The migration is idempotent.
"""
from django.db import migrations


def create_grid(apps, schema_editor):
    Location = apps.get_model("warehouse", "Location")
    Shuttle = apps.get_model("warehouse", "Shuttle")
    for row in range(1, 6):
        for column in "ABCDE":
            code = f"{column}{row}"
            Location.objects.get_or_create(
                code=code,
                defaults={"column": column, "row": row, "kind": "transfer" if code == "A1" else "storage"},
            )
    Shuttle.objects.get_or_create(
        identifier="SHUTTLE-01", defaults={"status": "idle", "battery_percent": 87, "current_location_code": "A1"}
    )


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [("warehouse", "0001_initial")]
    operations = [migrations.RunPython(create_grid, noop)]
