"""What Oracle's catalog says about a schema."""

from __future__ import annotations

from ruledesk.adapters.oracle import Database

_FLYWAY = "flyway_schema_history"


def constraints(admin: Database, owner: str) -> set[str]:
    """Every constraint with a name. NOT NULL has none."""
    with admin.transaction() as cursor:
        cursor.execute(
            """
            SELECT constraint_name
            FROM all_constraints
            WHERE owner = :owner AND table_name <> :flyway AND generated = 'USER NAME'
            """,
            owner=owner,
            flyway=_FLYWAY,
        )
        return {name for (name,) in cursor}


def departures(admin: Database, owner: str) -> list[tuple[str, str]]:
    """Where the schema leaves its own conventions."""
    with admin.transaction() as cursor:
        cursor.execute(
            """
            SELECT k.table_name || '.' || k.constraint_name, 'foreign key without an index'
            FROM all_constraints k
            JOIN all_cons_columns c
              ON c.owner = k.owner AND c.constraint_name = k.constraint_name AND c.position = 1
            WHERE k.owner = :owner AND k.constraint_type = 'R' AND NOT EXISTS
            (
                SELECT 1 FROM all_ind_columns i
                WHERE i.table_owner = c.owner AND i.table_name = c.table_name
                  AND i.column_name = c.column_name AND i.column_position = 1
            )
            UNION ALL
            SELECT table_name || '.' || search_condition_vc, 'constraint without a name'
            FROM all_constraints
            WHERE owner = :owner AND table_name <> :flyway AND generated = 'GENERATED NAME'
              AND NOT REGEXP_LIKE(search_condition_vc, '^"[^"]+" IS NOT NULL$')
            UNION ALL
            SELECT table_name || '.' || column_name, 'moment without a time zone'
            FROM all_tab_columns
            WHERE owner = :owner AND table_name <> :flyway
              AND REGEXP_LIKE(data_type, '^TIMESTAMP[(][0-9][)]$')
            UNION ALL
            SELECT t.table_name || '.' || t.column_name, 'day that can hold a time'
            FROM all_tab_columns t
            WHERE t.owner = :owner AND t.data_type = 'DATE' AND NOT EXISTS
            (
                SELECT 1 FROM all_constraints k
                WHERE k.owner = t.owner AND k.table_name = t.table_name
                  AND UPPER(k.search_condition_vc)
                      = t.column_name || ' = TRUNC(' || t.column_name || ')'
            )
            UNION ALL
            SELECT table_name || '.' || column_name, 'number without a size'
            FROM all_tab_columns
            WHERE owner = :owner AND table_name <> :flyway
              AND data_type = 'NUMBER' AND data_precision IS NULL
            UNION ALL
            SELECT table_name || '.' || column_name, 'text measured in bytes'
            FROM all_tab_columns
            WHERE owner = :owner AND table_name <> :flyway
              AND data_type = 'VARCHAR2' AND char_used = 'B'
            UNION ALL
            SELECT table_name || '.' || column_name, 'type ' || data_type
            FROM all_tab_columns
            WHERE owner = :owner AND table_name <> :flyway
              AND data_type IN ('CHAR', 'FLOAT', 'BINARY_FLOAT', 'BINARY_DOUBLE', 'LONG')
            """,
            owner=owner,
            flyway=_FLYWAY,
        )
        return list(cursor)
