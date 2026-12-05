"""
Repeatable SQLite migration script for CreatorPilot multi-user upgrade.

- Preserves the existing SQLite database (never deletes it).
- Safely adds `user_id` columns if missing.
- Optionally reassigns `local-user` records to a verified Supabase `owner_id` UUID.

Usage:
  python scripts/migrate_sqlite_owner.py --db creatorpilot.db --dry-run
  python scripts/migrate_sqlite_owner.py --db creatorpilot.db --owner-id <supabase-user-uuid>
"""

import argparse
import sqlite3

TABLES_WITH_USER_ID = [
    "instagram_accounts",
    "oauth_states",
    "publish_records",
    "auto_publisher_settings",
    "scheduled_posts",
    "ai_caption_history",
]


def column_exists(conn: sqlite3.Connection, table: str, column: str) -> bool:
    cur = conn.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cur.fetchall())


def migrate(db_path: str, owner_id: str | None, dry_run: bool) -> None:
    conn = sqlite3.connect(db_path)
    try:
        for table in TABLES_WITH_USER_ID:
            cur = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            )
            if not cur.fetchone():
                continue
            if not column_exists(conn, table, "user_id"):
                print(f"[schema] Adding user_id to {table}")
                if not dry_run:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN user_id VARCHAR(128) NOT NULL DEFAULT 'local-user'"
                    )

            if owner_id:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE user_id = 'local-user'"
                ).fetchone()[0]
                print(f"[data] {table}: {count} 'local-user' row(s) -> {owner_id}")
                if not dry_run and count > 0:
                    conn.execute(
                        f"UPDATE {table} SET user_id = ? WHERE user_id = 'local-user'",
                        (owner_id,),
                    )
        if not dry_run:
            conn.commit()
            print("Migration committed.")
        else:
            print("Dry run complete. No changes written.")
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="creatorpilot.db")
    parser.add_argument("--owner-id", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    migrate(args.db, args.owner_id, args.dry_run)
