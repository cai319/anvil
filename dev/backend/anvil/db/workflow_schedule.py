"""Transaction-local invalidation for workflow dispatch.

Versions are opaque equality tokens. Recreating a workflow under the same ID
must never match an acknowledgement from its previous lifetime. Retry times
remain on the canonical Slice and legacy Step, in the same write as the mark.
"""
import sqlite3


def ensure_workflow_schedule(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workflow_schedule (
            workflow_id TEXT PRIMARY KEY, version BLOB NOT NULL
        ) WITHOUT ROWID""")
    conn.execute("INSERT OR IGNORE INTO workflow_schedule "
                 "SELECT id, randomblob(16) FROM workflows")
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS schedule_workflow_insert AFTER INSERT ON workflows
        BEGIN
            INSERT INTO workflow_schedule VALUES (NEW.id, randomblob(16))
            ON CONFLICT(workflow_id) DO UPDATE SET version=excluded.version;
        END""")
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS schedule_workflow_delete AFTER DELETE ON workflows
        BEGIN
            DELETE FROM workflow_schedule WHERE workflow_id=OLD.id;
        END""")
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS schedule_workflow_update AFTER UPDATE ON workflows
        BEGIN
            UPDATE workflow_schedule SET version=randomblob(16) WHERE workflow_id=NEW.id;
        END""")
    # Includes direct SQL, old writers, Slice-only plans and ownership changes.
    for table in ("workflow_steps", "workflow_slices", "cycles", "work_item_edges"):
        for op, owners in (("INSERT", "NEW.workflow_id"), ("DELETE", "OLD.workflow_id"),
                           ("UPDATE", "OLD.workflow_id, NEW.workflow_id")):
            conn.execute(f"""
                CREATE TRIGGER IF NOT EXISTS schedule_{table}_{op} AFTER {op} ON {table}
                BEGIN
                    UPDATE workflow_schedule SET version=randomblob(16)
                    WHERE workflow_id IN ({owners});
                END""")
