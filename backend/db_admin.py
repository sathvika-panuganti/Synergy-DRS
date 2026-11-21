"""Back up SQLite and migrate account data to an empty PostgreSQL database."""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .services.database import DATABASE_ERRORS, DEFAULT_DB, HISTORY_ADDITIONS, Database

USER_COLUMNS = ("id", "username", "password_hash", "created_at", "beginner_guide_seen")
HISTORY_COLUMNS = ("id", "user_id", "drug1", "drug2", "cell_line", "score", "classification",
                   "created_at", *HISTORY_ADDITIONS)
COMPARISON_COLUMNS = ("id", "user_id", "created_at", "schema_version", "release_id", "card_inputs_json",
                      "results_json", "request_key", "request_hash")
TABLES = {"users": USER_COLUMNS, "prediction_history": HISTORY_COLUMNS}
COMPARISON_TABLE = "comparison_history"
LEGACY_COLUMN_DEFAULTS = dict.fromkeys(HISTORY_ADDITIONS, "NULL") | {"beginner_guide_seen": "0"}


def open_readonly(path):
    return sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def validate_sqlite(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise RuntimeError("SQLite integrity check failed.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise RuntimeError("SQLite contains history without a matching account.")
    for table, columns in TABLES.items():
        actual = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if set(columns) - LEGACY_COLUMN_DEFAULTS.keys() - actual:
            raise RuntimeError("The input is not a supported Synergy DRS account database.")
    relation = db.execute("SELECT type FROM sqlite_master WHERE type IN ('table', 'view') AND name = ? COLLATE NOCASE",
                          (COMPARISON_TABLE,)).fetchone()
    if relation and relation[0] != "table":
        raise RuntimeError("The input has an unsupported saved comparison table.")
    has_comparisons = relation is not None
    if has_comparisons:
        actual = {row[1] for row in db.execute(f"PRAGMA table_info({COMPARISON_TABLE})")}
        if set(COMPARISON_COLUMNS) - actual:
            raise RuntimeError("The input has an unsupported saved comparison table.")
    return has_comparisons


def backup_sqlite(source, destination):
    destination = Path(destination)
    with closing(open_readonly(source)) as existing:
        # Reserve a new private file and never overwrite any source or previous backup.
        descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        try:
            with closing(sqlite3.connect(destination)) as backup:
                existing.backup(backup)
                validate_sqlite(backup)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise


def migrate_sqlite(source, destination):
    """Copy account data, predictions, and comparison snapshots in one transaction."""
    with closing(open_readonly(source)) as snapshot:
        snapshot.execute("BEGIN")
        has_comparisons = validate_sqlite(snapshot)
        source_tables = TABLES | ({COMPARISON_TABLE: COMPARISON_COLUMNS} if has_comparisons else {})
        destination.initialize()
        with destination.connect(exclusive=True) as db:
            for table in (*TABLES, COMPARISON_TABLE, "account_sessions"):
                # Prevent writes between the empty check and verification during the transfer.
                db.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
                if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    raise RuntimeError("Destination is not empty; no account data was changed.")
            counts = {}
            for table, columns in source_tables.items():
                column_list = ", ".join(columns)
                source_columns = {row[1] for row in snapshot.execute(f"PRAGMA table_info({table})")}
                select = ", ".join(name if name in source_columns else LEGACY_COLUMN_DEFAULTS[name] for name in columns)
                source_query = f"SELECT {select} FROM {table} ORDER BY id"
                values = ", ".join(["%s"] * len(columns))
                with db.cursor() as cursor:
                    cursor.executemany(f"INSERT INTO {table} ({column_list}) VALUES ({values})",
                                       snapshot.execute(source_query))
                # Compare actual values, including legacy rows with missing model metadata.
                with db.cursor(name=f"verify_{table}") as cursor:
                    cursor.execute(f"SELECT {column_list} FROM {table} ORDER BY id")
                    count = 0
                    for old, new in zip(snapshot.execute(source_query), cursor, strict=True):
                        if old != tuple(new[name] for name in columns):
                            raise RuntimeError("Migration verification failed; no account data was changed.")
                        count += 1
                    counts[table] = count
                postgres_sequence = db.execute("SELECT pg_get_serial_sequence(%s, 'id') AS sequence",
                                               (table,)).fetchone()["sequence"]
                max_id = db.execute(f"SELECT COALESCE(MAX(id), 0) AS id FROM {table}").fetchone()["id"]
                sqlite_sequence = snapshot.execute("SELECT seq FROM sqlite_sequence WHERE name = ? COLLATE NOCASE",
                                                   (table,)).fetchone()
                next_id = max(max_id, sqlite_sequence[0] if sqlite_sequence else 0) + 1
                db.execute("SELECT setval(%s, %s, false)", (postgres_sequence, next_id))
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("destination", type=Path)
    backup.add_argument("--source", type=Path, default=Path(os.environ.get("SYNERGY_DATABASE_PATH") or DEFAULT_DB))
    migration = commands.add_parser("migrate")
    migration.add_argument("--source", type=Path, required=True, help="Path to a verified SQLite backup.")
    args = parser.parse_args()
    try:
        if args.action == "backup":
            backup_sqlite(args.source, args.destination)
            print("Created and verified the SQLite backup.")
        else:
            counts = migrate_sqlite(args.source, Database.postgres_from_env(production=True))
            print(f"Verified migration: {counts['users']} accounts, {counts['prediction_history']} predictions, "
                  f"{counts.get(COMPARISON_TABLE, 0)} comparisons.")
    except FileExistsError:
        parser.exit(1, "The backup destination already exists. Use a new filename.\n")
    except (*DATABASE_ERRORS, OSError, ValueError):
        parser.exit(1, "Database operation failed. Check the source, permissions, and connection settings.\n")
    except RuntimeError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
