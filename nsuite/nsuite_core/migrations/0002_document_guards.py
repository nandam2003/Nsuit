from django.db import migrations

DOCUMENTS = (
    "billing_salesinvoice",
    "purchasing_purchaseinvoice",
    "billing_salesreturn",
    "purchasing_purchasereturn",
)
ITEMS = (
    ("billing_salesitem", "billing_salesinvoice", "invoice_id"),
    ("purchasing_purchaseitem", "purchasing_purchaseinvoice", "invoice_id"),
    ("billing_salesreturnitem", "billing_salesreturn", "return_invoice_id"),
    ("purchasing_purchasereturnitem", "purchasing_purchasereturn", "return_invoice_id"),
)
IMMUTABLE = ("inventory_stockmovement", "ledger_paymentvoucher", "ledger_paymentallocation")
LEDGER_FIELDS = (
    "id", "tenant_id", "created_at", "party_id", "entry_date", "entry_type", "reference_no",
    "reference_id", "debit", "credit", "narration",
)


def install(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        schema_editor.execute("""
            CREATE FUNCTION nsuit_guard_final_document() RETURNS trigger AS $$
            BEGIN
                IF OLD.status IN ('FINAL', 'CANCELLED') THEN
                    RAISE EXCEPTION 'Finalized documents cannot be modified or deleted';
                END IF;
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql
        """)
        for table in DOCUMENTS:
            schema_editor.execute(
                f'CREATE TRIGGER nsuit_guard_document BEFORE UPDATE OR DELETE ON "{table}" '
                "FOR EACH ROW EXECUTE FUNCTION nsuit_guard_final_document()"
            )
        for table, parent, field in ITEMS:
            function = f"nsuit_guard_{table}"
            schema_editor.execute(f"""
                CREATE FUNCTION {function}() RETURNS trigger AS $$
                DECLARE parent_status text;
                BEGIN
                    IF TG_OP IN ('UPDATE', 'DELETE') THEN
                        SELECT status INTO parent_status FROM "{parent}" WHERE id = OLD."{field}" FOR UPDATE;
                        IF parent_status IN ('FINAL', 'CANCELLED') THEN
                            RAISE EXCEPTION 'Items of finalized documents cannot be modified';
                        END IF;
                    END IF;
                    IF TG_OP IN ('INSERT', 'UPDATE') THEN
                        SELECT status INTO parent_status FROM "{parent}" WHERE id = NEW."{field}" FOR UPDATE;
                        IF parent_status IN ('FINAL', 'CANCELLED') THEN
                            RAISE EXCEPTION 'Items of finalized documents cannot be modified';
                        END IF;
                    END IF;
                    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                    RETURN NEW;
                END;
                $$ LANGUAGE plpgsql
            """)
            schema_editor.execute(
                f'CREATE TRIGGER nsuit_guard_item BEFORE INSERT OR UPDATE OR DELETE ON "{table}" '
                f"FOR EACH ROW EXECUTE FUNCTION {function}()"
            )
        schema_editor.execute("""
            CREATE FUNCTION nsuit_guard_immutable() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'Posted records cannot be modified or deleted';
            END;
            $$ LANGUAGE plpgsql
        """)
        for table in IMMUTABLE:
            schema_editor.execute(
                f'CREATE TRIGGER nsuit_guard_immutable BEFORE UPDATE OR DELETE ON "{table}" '
                "FOR EACH ROW EXECUTE FUNCTION nsuit_guard_immutable()"
            )
        schema_editor.execute("""
            CREATE FUNCTION nsuit_guard_ledger() RETURNS trigger AS $$
            BEGIN
                IF TG_OP = 'DELETE' THEN
                    RAISE EXCEPTION 'Ledger entries cannot be deleted';
                END IF;
                IF (to_jsonb(OLD) - 'running_balance' - 'updated_at')
                    IS DISTINCT FROM (to_jsonb(NEW) - 'running_balance' - 'updated_at') THEN
                    RAISE EXCEPTION 'Ledger entry amounts and references cannot be modified';
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql
        """)
        schema_editor.execute(
            'CREATE TRIGGER nsuit_guard_ledger BEFORE UPDATE OR DELETE ON "ledger_partyledgerentry" '
            "FOR EACH ROW EXECUTE FUNCTION nsuit_guard_ledger()"
        )
    elif vendor == "sqlite":
        for table in DOCUMENTS:
            for operation in ("UPDATE", "DELETE"):
                name = f"nsuit_document_{operation.lower()}_{table}"
                schema_editor.execute(
                    f'CREATE TRIGGER "{name}" BEFORE {operation} ON "{table}" '
                    "WHEN OLD.status IN ('FINAL', 'CANCELLED') "
                    "BEGIN SELECT RAISE(ABORT, 'Finalized documents cannot be modified or deleted'); END"
                )
        for table, parent, field in ITEMS:
            for operation in ("INSERT", "UPDATE", "DELETE"):
                references = ("OLD", "NEW") if operation == "UPDATE" else (
                    ("NEW",) if operation == "INSERT" else ("OLD",)
                )
                conditions = [
                    f'(SELECT status FROM "{parent}" WHERE id = {reference}."{field}") IN (\'FINAL\', \'CANCELLED\')'
                    for reference in references
                ]
                name = f"nsuit_item_{operation.lower()}_{table}"
                schema_editor.execute(
                    f'CREATE TRIGGER "{name}" BEFORE {operation} ON "{table}" '
                    f"WHEN {' OR '.join(conditions)} "
                    "BEGIN SELECT RAISE(ABORT, 'Items of finalized documents cannot be modified'); END"
                )
        for table in IMMUTABLE:
            for operation in ("UPDATE", "DELETE"):
                name = f"nsuit_immutable_{operation.lower()}_{table}"
                schema_editor.execute(
                    f'CREATE TRIGGER "{name}" BEFORE {operation} ON "{table}" '
                    "BEGIN SELECT RAISE(ABORT, 'Posted records cannot be modified or deleted'); END"
                )
        changes = " OR ".join(f'OLD."{field}" IS NOT NEW."{field}"' for field in LEDGER_FIELDS)
        schema_editor.execute(
            'CREATE TRIGGER nsuit_ledger_update BEFORE UPDATE ON "ledger_partyledgerentry" '
            f"WHEN {changes} BEGIN SELECT RAISE(ABORT, 'Ledger entry amounts and references cannot be modified'); END"
        )
        schema_editor.execute(
            'CREATE TRIGGER nsuit_ledger_delete BEFORE DELETE ON "ledger_partyledgerentry" '
            "BEGIN SELECT RAISE(ABORT, 'Ledger entries cannot be deleted'); END"
        )
    else:
        raise RuntimeError(f"Document guards do not support database backend {vendor!r}.")


def uninstall(apps, schema_editor):
    vendor = schema_editor.connection.vendor
    if vendor == "postgresql":
        for table in DOCUMENTS:
            schema_editor.execute(f'DROP TRIGGER nsuit_guard_document ON "{table}"')
        for table, _, _ in ITEMS:
            schema_editor.execute(f'DROP TRIGGER nsuit_guard_item ON "{table}"')
            schema_editor.execute(f"DROP FUNCTION nsuit_guard_{table}()")
        for table in IMMUTABLE:
            schema_editor.execute(f'DROP TRIGGER nsuit_guard_immutable ON "{table}"')
        schema_editor.execute('DROP TRIGGER nsuit_guard_ledger ON "ledger_partyledgerentry"')
        for name in ("nsuit_guard_final_document", "nsuit_guard_immutable", "nsuit_guard_ledger"):
            schema_editor.execute(f"DROP FUNCTION {name}()")
    elif vendor == "sqlite":
        for table in DOCUMENTS:
            for operation in ("update", "delete"):
                schema_editor.execute(f'DROP TRIGGER "nsuit_document_{operation}_{table}"')
        for table, _, _ in ITEMS:
            for operation in ("insert", "update", "delete"):
                schema_editor.execute(f'DROP TRIGGER "nsuit_item_{operation}_{table}"')
        for table in IMMUTABLE:
            for operation in ("update", "delete"):
                schema_editor.execute(f'DROP TRIGGER "nsuit_immutable_{operation}_{table}"')
        schema_editor.execute('DROP TRIGGER "nsuit_ledger_update"')
        schema_editor.execute('DROP TRIGGER "nsuit_ledger_delete"')
    else:
        raise RuntimeError(f"Document guards do not support database backend {vendor!r}.")


class Migration(migrations.Migration):
    dependencies = [
        ("nsuite_core", "0001_initial"),
        ("billing", "0006_salesreturn_agency_snapshot_and_more"),
        ("purchasing", "0004_purchaseinvoice_agency_snapshot_and_more"),
        ("inventory", "0002_alter_stockmovement_movement_type_quarantinedstock"),
        ("ledger", "0004_alter_partyledgerentry_entry_type_and_more"),
        ("tenants", "0003_alter_invoicesequence_series_type"),
    ]

    operations = [migrations.RunPython(install, uninstall)]
