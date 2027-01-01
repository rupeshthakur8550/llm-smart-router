"""CLI entrypoint for SQLite-to-PostgreSQL data migration."""

from __future__ import annotations

import argparse

from llm_playground.db.migrate import migrate_sqlite_to_postgres


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate llm-playground SQLite DB to PostgreSQL")
    parser.add_argument("--sqlite-path", required=True, help="Path to source SQLite database file")
    parser.add_argument("--postgres-url", required=True, help="Target PostgreSQL SQLAlchemy URL")
    parser.add_argument(
        "--no-create-schema",
        action="store_true",
        help="Assume target schema was already created by Alembic",
    )
    args = parser.parse_args()
    counts = migrate_sqlite_to_postgres(
        args.sqlite_path,
        args.postgres_url,
        auto_create_schema=not args.no_create_schema,
    )
    for table, count in counts.items():
        print(f"{table}: {count} rows")


if __name__ == "__main__":
    main()
