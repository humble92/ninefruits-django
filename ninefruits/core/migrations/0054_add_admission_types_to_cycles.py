from django.db import migrations

from ninefruits.core.db import SqlFile

FILE = "2026_11_28_000200_add_admission_types_to_cycles.sql"


class Migration(migrations.Migration):
    dependencies = [("core", "0053_add_program_scope_to_year_level_runs")]

    operations = [
        migrations.RunSQL(SqlFile.read(f"schema/{FILE}"), reverse_sql=SqlFile.read(f"schema/reverse/{FILE}")),
    ]
