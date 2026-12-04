#!/usr/bin/env python3
"""
MCP Server for CSV File Management
Loads CSV files from a folder into a temporary SQLite database and provides SQL query capabilities.

Every tool returns a JSON object with at least ``function_results_id`` and ``status``
(``"success"`` or ``"error"``); errors also carry a ``message``.
"""

import importlib
import json
import os
import sqlite3
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

# MCP SDK 2.x renamed FastMCP to MCPServer; support both major versions.
try:
    _server_cls: Any = importlib.import_module("mcp.server.mcpserver").MCPServer
    MCP_SDK_V2 = True
except ImportError:
    _server_cls = importlib.import_module("mcp.server.fastmcp").FastMCP
    MCP_SDK_V2 = False

# Initialize the MCP server
mcp: Any = _server_cls("CSV Database Server")

# Global variables to store database connection and loaded tables
_db_connection: Optional[sqlite3.Connection] = None
_loaded_tables: Dict[str, str] = {}  # table_name -> csv_file_path
_db_path: Optional[str] = None

NO_DB_MESSAGE = "No database loaded. Use load_csv_folder tool first."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _new_id() -> str:
    return str(uuid.uuid4())[:8]


def _ok(result_id: str, **data: Any) -> str:
    """Build a JSON success response."""
    return json.dumps(
        {"function_results_id": result_id, "status": "success", **data},
        indent=2,
        default=str,
    )


def _err(result_id: str, message: str, **data: Any) -> str:
    """Build a JSON error response."""
    return json.dumps(
        {"function_results_id": result_id, "status": "error", "message": message, **data},
        indent=2,
        default=str,
    )


def _q(identifier: str) -> str:
    """Quote an SQLite identifier (table or column name) safely."""
    return '"' + identifier.replace('"', '""') + '"'


def _pct(part: float, total: float) -> float:
    return round(part / total * 100, 1) if total else 0.0


def _table_exists(cursor: sqlite3.Cursor, table_name: str) -> bool:
    cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,))
    return cursor.fetchone() is not None


def _table_not_found(result_id: str, table_name: str) -> str:
    return _err(
        result_id,
        f"Table '{table_name}' not found.",
        available_tables=list(_loaded_tables.keys()),
    )


def _column_names(cursor: sqlite3.Cursor, table_name: str) -> List[str]:
    cursor.execute(f"PRAGMA table_info({_q(table_name)})")
    return [col[1] for col in cursor.fetchall()]


def _is_numeric_column(cursor: sqlite3.Cursor, table_name: str, column: str) -> bool:
    """True if the column has at least one value and every non-null value is a number."""
    t, c = _q(table_name), _q(column)
    cursor.execute(
        f"SELECT COUNT(*), SUM(CASE WHEN typeof({c}) IN ('integer', 'real') THEN 1 ELSE 0 END) "
        f"FROM {t} WHERE {c} IS NOT NULL"
    )
    non_null, numeric = cursor.fetchone()
    return bool(non_null) and non_null == numeric


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@mcp.tool()
def get_database_schema() -> str:
    """Get the current database schema showing all loaded tables
    and their structure
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = cursor.fetchall()

        if not tables:
            return _ok(rid, message="Database is empty. No tables loaded.", tables=[])

        schema_data = []
        for (table_name,) in tables:
            cursor.execute(f"PRAGMA table_info({_q(table_name)})")
            columns = cursor.fetchall()
            cursor.execute(f"SELECT COUNT(*) FROM {_q(table_name)}")
            schema_data.append(
                {
                    "name": table_name,
                    "columns": [
                        {"name": col[1], "type": col[2], "not_null": bool(col[3])}
                        for col in columns
                    ],
                    "row_count": cursor.fetchone()[0],
                }
            )

        return _ok(rid, tables=schema_data)

    except Exception as e:
        return _err(rid, f"Error retrieving schema: {e}")


@mcp.tool()
def list_loaded_tables() -> str:
    """List all currently loaded tables with their source CSV files"""
    rid = _new_id()
    if not _loaded_tables:
        return _ok(rid, message="No tables loaded.", tables=[])

    return _ok(
        rid,
        tables=[{"name": name, "source_csv": path} for name, path in _loaded_tables.items()],
    )


@mcp.tool()
def load_csv_folder(folder_path: str, table_prefix: str = "") -> str:
    """
    Load all CSV files from a folder into a temporary SQLite database.

    Args:
        folder_path: Path to folder containing CSV files
        table_prefix: Optional prefix for table names

    Returns:
        JSON with details of loaded files
    """
    rid = _new_id()
    global _db_connection, _loaded_tables, _db_path

    try:
        folder = Path(folder_path).expanduser()
        if not folder.exists():
            return _err(rid, f"Folder '{folder_path}' does not exist.")
        if not folder.is_dir():
            return _err(rid, f"'{folder_path}' is not a directory.")

        csv_files = sorted(folder.glob("*.csv"))
        if not csv_files:
            return _err(rid, f"No CSV files found in '{folder_path}'.")

        # Replace any previous database (and remove its temp file)
        cleanup()

        temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        _db_path = temp_db.name
        temp_db.close()

        _db_connection = sqlite3.connect(_db_path, check_same_thread=False)
        _loaded_tables = {}

        files_loaded: List[Dict[str, Any]] = []
        for csv_file in csv_files:
            try:
                table_name = table_prefix + csv_file.stem.replace("-", "_").replace(" ", "_")

                # Try common separators; keep the first that yields more than one column
                df: Optional[pd.DataFrame] = None
                for sep in [";", ",", "\t"]:
                    try:
                        df = pd.read_csv(csv_file, sep=sep, encoding="utf-8")
                        if len(df.columns) > 1:
                            break
                    except Exception:
                        continue
                if df is None:
                    df = pd.read_csv(csv_file)

                df.to_sql(table_name, _db_connection, index=False, if_exists="replace")
                _loaded_tables[table_name] = str(csv_file)
                files_loaded.append(
                    {
                        "filename": csv_file.name,
                        "table_name": table_name,
                        "rows": len(df),
                        "columns": len(df.columns),
                        "status": "success",
                    }
                )
            except Exception as e:
                files_loaded.append(
                    {"filename": csv_file.name, "status": "error", "message": str(e)}
                )

        successful = len(_loaded_tables)
        payload: Dict[str, Any] = {
            "database_path": _db_path,
            "successful_loads": successful,
            "total_files": len(csv_files),
            "files": files_loaded,
        }
        if successful == 0:
            return _err(rid, "None of the CSV files could be loaded.", **payload)
        return _ok(rid, **payload)

    except Exception as e:
        return _err(rid, str(e))


@mcp.tool()
def execute_sql_query(query: str, limit: int = 100) -> str:
    """
    Execute any SQL query on the loaded database.

    Args:
        query: Any SQL query to execute (SELECT, WITH, PRAGMA, INSERT, UPDATE, DELETE, CREATE, ...)
        limit: Maximum number of rows to return when the query has no LIMIT clause (default: 100)

    Returns:
        Query results formatted as JSON
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        query_upper = query.strip().upper()
        query_type = query_upper.split()[0] if query_upper else "UNKNOWN"
        cursor.execute(query)

        if cursor.description is not None:
            # Statement returned a result set (SELECT, WITH ... SELECT, PRAGMA, ...)
            column_names = [desc[0] for desc in cursor.description]
            limited = False
            if "LIMIT" not in query_upper and limit > 0:
                rows = cursor.fetchmany(limit + 1)
                if len(rows) > limit:
                    rows = rows[:limit]
                    limited = True
            else:
                rows = cursor.fetchall()

            data = [dict(zip(column_names, row)) for row in rows]
            return _ok(
                rid,
                query_type=query_type,
                columns=column_names,
                row_count=len(data),
                limited=limited,
                data=data,
            )

        _db_connection.commit()
        return _ok(
            rid,
            query_type=query_type,
            rows_affected=cursor.rowcount,
            message=f"{query_type} executed successfully",
        )

    except Exception as e:
        # Return the raw SQLite error so the LLM can correct its query
        return _err(rid, str(e))


@mcp.tool()
def get_table_info(table_name: str) -> str:
    """
    Get detailed information about a specific table.

    Args:
        table_name: Name of the table to inspect

    Returns:
        JSON with columns, row count, source file and up to 5 sample rows
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        if not _table_exists(cursor, table_name):
            return _table_not_found(rid, table_name)

        t = _q(table_name)
        cursor.execute(f"PRAGMA table_info({t})")
        columns = [
            {"name": col[1], "type": col[2], "not_null": bool(col[3])} for col in cursor.fetchall()
        ]

        cursor.execute(f"SELECT COUNT(*) FROM {t}")
        row_count = cursor.fetchone()[0]

        cursor.execute(f"SELECT * FROM {t} LIMIT 5")
        sample_columns = [desc[0] for desc in cursor.description]
        sample_data = [dict(zip(sample_columns, row)) for row in cursor.fetchall()]

        return _ok(
            rid,
            table_name=table_name,
            source_csv=_loaded_tables.get(table_name),
            columns=columns,
            row_count=row_count,
            sample_data=sample_data,
        )

    except Exception as e:
        return _err(rid, f"Error getting table info: {e}")


@mcp.tool()
def create_index(table_name: str, column_name: str, index_name: str = "") -> str:
    """
    Create an index on a table column for better query performance.

    Args:
        table_name: Name of the table
        column_name: Name of the column to index
        index_name: Optional custom index name

    Returns:
        JSON status
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        if not _table_exists(cursor, table_name):
            return _table_not_found(rid, table_name)
        available = _column_names(cursor, table_name)
        if column_name not in available:
            return _err(
                rid,
                f"Column '{column_name}' not found in table '{table_name}'.",
                available_columns=available,
            )

        index_name = index_name or f"idx_{table_name}_{column_name}"
        query = (
            f"CREATE INDEX IF NOT EXISTS {_q(index_name)} "
            f"ON {_q(table_name)} ({_q(column_name)})"
        )
        cursor.execute(query)
        _db_connection.commit()

        return _ok(
            rid,
            table_name=table_name,
            column_name=column_name,
            index_name=index_name,
            sql_query=query,
            message=f"Index '{index_name}' created successfully on {table_name}.{column_name}",
        )

    except Exception as e:
        return _err(rid, f"Error creating index: {e}")


@mcp.tool()
def backup_database(backup_path: str) -> str:
    """
    Create a backup of the current database to a file.

    Args:
        backup_path: Path where to save the backup file

    Returns:
        JSON status
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        backup_conn = sqlite3.connect(backup_path)
        try:
            _db_connection.backup(backup_conn)
        finally:
            backup_conn.close()

        return _ok(
            rid,
            backup_path=backup_path,
            message=f"Database backed up successfully to: {backup_path}",
        )

    except Exception as e:
        return _err(rid, f"Error creating backup: {e}")


@mcp.tool()
def export_table_to_csv(
    table_name: str, output_path: str, include_header: bool = True, separator: str = ";"
) -> str:
    """
    Export a table to a CSV file.

    Args:
        table_name: Name of the table to export
        output_path: Path for the output CSV file
        include_header: Whether to include column headers
        separator: Field separator (default ";")

    Returns:
        JSON status
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        if not _table_exists(_db_connection.cursor(), table_name):
            return _table_not_found(rid, table_name)

        df = pd.read_sql_query(f"SELECT * FROM {_q(table_name)}", _db_connection)
        df.to_csv(output_path, index=False, header=include_header, sep=separator, encoding="utf-8")

        return _ok(
            rid,
            table_name=table_name,
            output_path=output_path,
            rows_exported=len(df),
            message=f"Table '{table_name}' exported successfully to: {output_path}",
        )

    except Exception as e:
        return _err(rid, f"Error exporting table: {e}")


@mcp.tool()
def get_query_plan(query: str) -> str:
    """
    Get the execution plan for a query to understand performance.

    Args:
        query: SQL query to analyze

    Returns:
        JSON with the query execution plan steps
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        cursor.execute(f"EXPLAIN QUERY PLAN {query}")
        steps = [{"id": row[0], "parent": row[1], "detail": row[3]} for row in cursor.fetchall()]
        return _ok(rid, query=query, steps=steps)

    except Exception as e:
        return _err(rid, f"Error getting query plan: {e}")


@mcp.tool()
def clear_database() -> str:
    """
    Clear the temporary database and remove all loaded tables.

    Returns:
        JSON status
    """
    rid = _new_id()
    try:
        table_count = len(_loaded_tables)
        cleanup()
        return _ok(
            rid,
            tables_removed=table_count,
            message=f"Database cleared. Removed {table_count} tables.",
        )

    except Exception as e:
        return _err(rid, str(e))


@mcp.tool()
def get_column_stats(table_name: str, column_name: str) -> str:
    """
    Get statistical summary for a specific column.

    Args:
        table_name: Name of the table
        column_name: Name of the column to analyze

    Returns:
        JSON with count, nulls, unique values, numeric stats and most common values
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        if not _table_exists(cursor, table_name):
            return _table_not_found(rid, table_name)
        available = _column_names(cursor, table_name)
        if column_name not in available:
            return _err(
                rid,
                f"Column '{column_name}' not found in table '{table_name}'.",
                available_columns=available,
            )

        t, c = _q(table_name), _q(column_name)
        cursor.execute(f"SELECT COUNT(*), COUNT({c}), COUNT(DISTINCT {c}) FROM {t}")
        total_rows, non_null_count, unique_count = cursor.fetchone()
        null_count = total_rows - non_null_count

        numeric: Optional[Dict[str, Any]] = None
        if _is_numeric_column(cursor, table_name, column_name):
            cursor.execute(f"SELECT MIN({c}), MAX({c}), AVG({c}) FROM {t}")
            min_val, max_val, avg_val = cursor.fetchone()
            numeric = {"min": min_val, "max": max_val, "average": round(avg_val, 4)}

        cursor.execute(
            f"SELECT {c}, COUNT(*) AS freq FROM {t} WHERE {c} IS NOT NULL "
            f"GROUP BY {c} ORDER BY freq DESC LIMIT 5"
        )
        top_values = [
            {"value": value, "count": freq, "percentage": _pct(freq, total_rows)}
            for value, freq in cursor.fetchall()
        ]

        return _ok(
            rid,
            table_name=table_name,
            column_name=column_name,
            total_rows=total_rows,
            non_null_count=non_null_count,
            null_count=null_count,
            null_percentage=_pct(null_count, total_rows),
            unique_count=unique_count,
            numeric_stats=numeric,
            most_common_values=top_values,
        )

    except Exception as e:
        return _err(rid, f"Error analyzing column: {e}")


@mcp.tool()
def find_duplicates(table_name: str, columns: str = "all") -> str:
    """
    Find duplicate rows in a table.

    Args:
        table_name: Name of the table to check
        columns: Comma-separated column names to check for duplicates, or "all" for all columns

    Returns:
        JSON with duplicate groups (top 10) and totals
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        if not _table_exists(cursor, table_name):
            return _table_not_found(rid, table_name)
        all_columns = _column_names(cursor, table_name)

        if columns.strip().lower() == "all":
            check_columns = all_columns
        else:
            check_columns = [col.strip() for col in columns.split(",") if col.strip()]
            invalid_cols = [col for col in check_columns if col not in all_columns]
            if invalid_cols:
                return _err(
                    rid,
                    f"Invalid columns: {invalid_cols}",
                    available_columns=all_columns,
                )

        t = _q(table_name)
        column_list = ", ".join(_q(col) for col in check_columns)
        cursor.execute(
            f"SELECT {column_list}, COUNT(*) AS duplicate_count FROM {t} "
            f"GROUP BY {column_list} HAVING COUNT(*) > 1 ORDER BY duplicate_count DESC"
        )
        duplicates = cursor.fetchall()

        groups = [
            {"values": dict(zip(check_columns, row[:-1])), "count": row[-1]}
            for row in duplicates[:10]
        ]
        total_duplicate_rows = sum(row[-1] - 1 for row in duplicates)

        return _ok(
            rid,
            table_name=table_name,
            columns_checked=check_columns,
            duplicate_groups=len(duplicates),
            total_duplicate_rows=total_duplicate_rows,
            top_duplicate_groups=groups,
            message=(
                "No duplicate rows found."
                if not duplicates
                else f"Found {len(duplicates)} duplicate groups."
            ),
        )

    except Exception as e:
        return _err(rid, f"Error finding duplicates: {e}")


@mcp.tool()
def analyze_missing_data(table_name: str) -> str:
    """
    Analyze missing data patterns in a table.

    Args:
        table_name: Name of the table to analyze

    Returns:
        JSON with null / empty-string counts per column, sorted by missing percentage
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        if not _table_exists(cursor, table_name):
            return _table_not_found(rid, table_name)

        t = _q(table_name)
        cursor.execute(f"SELECT COUNT(*) FROM {t}")
        total_rows = cursor.fetchone()[0]

        missing_info = []
        for column in _column_names(cursor, table_name):
            c = _q(column)
            cursor.execute(
                f"SELECT COUNT(*) - COUNT({c}), "
                f"COALESCE(SUM(CASE WHEN {c} = '' THEN 1 ELSE 0 END), 0) FROM {t}"
            )
            null_count, empty_count = cursor.fetchone()
            missing = null_count + empty_count
            missing_info.append(
                {
                    "column": column,
                    "missing_count": missing,
                    "missing_percentage": _pct(missing, total_rows),
                    "null_count": null_count,
                    "empty_count": empty_count,
                }
            )

        missing_info.sort(key=lambda x: x["missing_percentage"], reverse=True)

        return _ok(
            rid,
            table_name=table_name,
            total_rows=total_rows,
            columns=missing_info,
            high_missing_columns=[
                i["column"] for i in missing_info if i["missing_percentage"] > 50
            ],
            complete_columns=[i["column"] for i in missing_info if i["missing_count"] == 0],
        )

    except Exception as e:
        return _err(rid, f"Error analyzing missing data: {e}")


@mcp.tool()
def get_data_summary(table_name: str) -> str:
    """
    Get a comprehensive summary of the table data.

    Args:
        table_name: Name of the table to summarize

    Returns:
        JSON overview: dimensions, numeric / text columns and data quality
    """
    rid = _new_id()
    if not _db_connection:
        return _err(rid, NO_DB_MESSAGE)

    try:
        cursor = _db_connection.cursor()
        if not _table_exists(cursor, table_name):
            return _table_not_found(rid, table_name)

        t = _q(table_name)
        cursor.execute(f"SELECT COUNT(*) FROM {t}")
        total_rows = cursor.fetchone()[0]
        columns = _column_names(cursor, table_name)

        numeric_cols: List[Dict[str, Any]] = []
        text_cols: List[Dict[str, Any]] = []
        for column in columns:
            c = _q(column)
            if _is_numeric_column(cursor, table_name, column):
                cursor.execute(f"SELECT MIN({c}), MAX({c}), COUNT(DISTINCT {c}) FROM {t}")
                min_val, max_val, unique_count = cursor.fetchone()
                numeric_cols.append(
                    {"name": column, "min": min_val, "max": max_val, "unique_values": unique_count}
                )
            else:
                cursor.execute(
                    f"SELECT COUNT(DISTINCT {c}) FROM {t} WHERE {c} IS NOT NULL AND {c} != ''"
                )
                unique_count = cursor.fetchone()[0]
                if total_rows and unique_count == total_rows:
                    kind = "identifier"
                elif unique_count < 20:
                    kind = "categorical"
                else:
                    kind = "text"
                text_cols.append({"name": column, "unique_values": unique_count, "kind": kind})

        rows_with_missing = 0
        if columns and total_rows:
            condition = " OR ".join(f"{_q(col)} IS NULL OR {_q(col)} = ''" for col in columns)
            cursor.execute(f"SELECT COUNT(*) FROM {t} WHERE {condition}")
            rows_with_missing = cursor.fetchone()[0]
        complete_rows = total_rows - rows_with_missing

        return _ok(
            rid,
            table_name=table_name,
            rows=total_rows,
            columns=len(columns),
            numeric_columns=numeric_cols,
            text_columns=text_cols,
            data_quality={
                "complete_rows": complete_rows,
                "complete_rows_percentage": _pct(complete_rows, total_rows),
                "rows_with_missing": rows_with_missing,
                "rows_with_missing_percentage": _pct(rows_with_missing, total_rows),
            },
        )

    except Exception as e:
        return _err(rid, f"Error generating data summary: {e}")


@mcp.prompt()
def analyze_data_prompt(table_name: str, analysis_type: str = "summary") -> str:
    """
    Generate a prompt for analyzing data in a specific table.

    Args:
        table_name: Name of the table to analyze
        analysis_type: Type of analysis (summary, trends, insights, etc.)
    """
    if table_name not in _loaded_tables:
        available_tables = list(_loaded_tables.keys())
        return f"Table '{table_name}' not found. Available tables: {available_tables}"

    return f"""Please analyze the data in table '{table_name}' and provide a {analysis_type}.

Available analysis types:
- summary: Basic statistics and data overview
- trends: Identify patterns and trends in the data
- insights: Generate business insights from the data
- quality: Assess data quality and identify issues

Use the execute_sql_query tool to explore the data and provide your analysis."""


def cleanup() -> None:
    """Close the database connection and remove the temporary database file"""
    global _db_connection, _db_path, _loaded_tables

    if _db_connection:
        try:
            _db_connection.close()
        except Exception:
            pass
        _db_connection = None

    if _db_path and os.path.exists(_db_path):
        try:
            os.unlink(_db_path)
        except Exception:
            pass  # Ignore errors during cleanup
    _db_path = None
    _loaded_tables = {}


def _log(message: str = "") -> None:
    # stdout is the MCP protocol channel for the stdio transport, so log to stderr
    print(message, file=sys.stderr)


def main() -> None:
    """Main entry point for the MCP server"""
    import argparse
    import atexit

    atexit.register(cleanup)

    parser = argparse.ArgumentParser(
        description="CSV Database MCP Server - Analyze CSV files with AI assistance",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Start server and immediately analyze CSV files in a folder
  mcp-csv-database --csv-folder /path/to/data

  # Start with custom table prefix
  mcp-csv-database --csv-folder ./sales_data --table-prefix sales_

  # Start with HTTP transport for remote access
  mcp-csv-database --csv-folder ./data --transport sse --port 8080

Available analysis tools once started:
  • get_data_summary(table_name) - Comprehensive data overview
  • get_column_stats(table_name, column_name) - Detailed column analysis
  • analyze_missing_data(table_name) - Data quality assessment
  • find_duplicates(table_name) - Duplicate detection
  • execute_sql_query(query) - Custom SQL analysis
        """,
    )
    parser.add_argument(
        "folder_path",
        nargs="?",
        help="Path to folder containing CSV files to analyze (recommended)",
    )
    parser.add_argument(
        "--csv-folder",
        type=str,
        help="Alternative way to specify CSV folder path",
    )
    parser.add_argument(
        "--table-prefix",
        type=str,
        default="",
        help="Optional prefix for table names (e.g., 'sales_')",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="Transport type: stdio (local), sse or streamable-http (remote)",
    )
    parser.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="Host for HTTP transports (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=3000,
        help="Port for HTTP transports (default: 3000)",
    )

    args = parser.parse_args()

    _log("🗃️  CSV Database MCP Server - Analyze CSV files with AI assistance")

    csv_folder_path = args.folder_path or args.csv_folder
    if csv_folder_path:
        _log(f"📁 Auto-loading CSV files from: {csv_folder_path}")
        _log(load_csv_folder(csv_folder_path, args.table_prefix))
    else:
        _log("💡 Tip: start with a CSV folder to load files on startup:")
        _log("   mcp-csv-database /path/to/your/csv/files")

    if args.transport == "stdio":
        mcp.run()
    else:
        _log(f"🌐 Listening on http://{args.host}:{args.port} ({args.transport})")
        if MCP_SDK_V2:
            mcp.run(transport=args.transport, host=args.host, port=args.port)
        else:
            mcp.settings.host = args.host
            mcp.settings.port = args.port
            mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
