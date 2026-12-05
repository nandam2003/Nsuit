from django.db import migrations


def install(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    table = "ledger_purchasepaymentallocation"
    if vendor == "postgresql":
        schema_editor.execute(
            f'CREATE TRIGGER nsuit_guard_immutable BEFORE UPDATE OR DELETE ON "{table}" '
            "FOR EACH ROW EXECUTE FUNCTION nsuit_guard_immutable()"
        )
    elif vendor == "sqlite":
        for operation in ("UPDATE", "DELETE"):
            schema_editor.execute(
                f'CREATE TRIGGER "nsuit_immutable_{operation.lower()}_{table}" BEFORE {operation} ON "{table}" '
                "BEGIN SELECT RAISE(ABORT, 'Posted records cannot be modified or deleted'); END"
            )
    else:
        raise RuntimeError(f"Allocation guards do not support database backend {vendor!r}.")


def uninstall(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    table = "ledger_purchasepaymentallocation"
    if vendor == "postgresql":
        schema_editor.execute(f'DROP TRIGGER nsuit_guard_immutable ON "{table}"')
    elif vendor == "sqlite":
        for operation in ("update", "delete"):
            schema_editor.execute(f'DROP TRIGGER "nsuit_immutable_{operation}_{table}"')
    else:
        raise RuntimeError(f"Allocation guards do not support database backend {vendor!r}.")


class Migration(migrations.Migration):
    dependencies = [
        ("ledger", "0005_purchasepaymentallocation"),
        ("nsuite_core", "0002_document_guards"),
    ]

    operations = [migrations.RunPython(install, uninstall)]
