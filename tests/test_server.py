#!/usr/bin/env python3
"""
Tests for the MCP CSV Database Server
"""

import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict

import pandas as pd
import pytest

import mcp_csv_database.server as server_module
from mcp_csv_database.server import (
    analyze_missing_data,
    backup_database,
    clear_database,
    create_index,
    execute_sql_query,
    export_table_to_csv,
    find_duplicates,
    get_column_stats,
    get_data_summary,
    get_database_schema,
    get_query_plan,
    get_table_info,
    list_loaded_tables,
    load_csv_folder,
)

ALL_TABLE_TOOLS = [
    lambda: get_database_schema(),
    lambda: execute_sql_query("SELECT 1"),
    lambda: get_table_info("t"),
    lambda: create_index("t", "c"),
    lambda: backup_database("/tmp/never.db"),
    lambda: export_table_to_csv("t", "/tmp/never.csv"),
    lambda: get_query_plan("SELECT 1"),
    lambda: get_column_stats("t", "c"),
    lambda: find_duplicates("t"),
    lambda: analyze_missing_data("t"),
    lambda: get_data_summary("t"),
]


def j(result: str) -> Dict[str, Any]:
    """Parse a tool response and check the common envelope."""
    data = json.loads(result)
    assert isinstance(data, dict)
    assert len(data["function_results_id"]) == 8
    assert data["status"] in ("success", "error")
    return data


class TestCSVDatabaseServer:
    """Test suite for CSV Database Server functionality"""

    def setup_method(self) -> None:
        clear_database()

    def teardown_method(self) -> None:
        clear_database()

    @pytest.fixture
    def sample_data_dir(self):  # type: ignore[no-untyped-def]
        """Create a temporary directory with sample CSV files"""
        temp_dir = Path(tempfile.mkdtemp())
        pd.DataFrame(
            {
                "date": ["2023-01-01", "2023-01-02", "2023-01-03"],
                "product": ["Widget A", "Widget B", "Widget A"],
                "category": ["Electronics", "Electronics", "Electronics"],
                "quantity": [10, 5, 8],
                "price": [29.99, 49.99, 29.99],
            }
        ).to_csv(temp_dir / "sales.csv", index=False)
        pd.DataFrame(
            {
                "customer_id": [1, 2, 3],
                "name": ["Alice", "Bob", "Carol"],
                "city": ["NYC", "LA", "Chicago"],
            }
        ).to_csv(temp_dir / "customers.csv", index=False)

        yield temp_dir

        clear_database()
        shutil.rmtree(temp_dir)

    # --- loading -----------------------------------------------------------

    def test_load_csv_folder(self, sample_data_dir: Path) -> None:
        data = j(load_csv_folder(str(sample_data_dir)))
        assert data["status"] == "success"
        assert data["successful_loads"] == 2
        assert data["total_files"] == 2
        assert {f["table_name"] for f in data["files"]} == {"sales", "customers"}
        assert len(server_module._loaded_tables) == 2

    def test_load_csv_folder_with_prefix(self, sample_data_dir: Path) -> None:
        data = j(load_csv_folder(str(sample_data_dir), table_prefix="test_"))
        assert {f["table_name"] for f in data["files"]} == {"test_sales", "test_customers"}
        assert "test_sales" in server_module._loaded_tables

    def test_load_semicolon_separated(self, tmp_path: Path) -> None:
        (tmp_path / "eu.csv").write_text("a;b\n1;2\n3;4\n")
        data = j(load_csv_folder(str(tmp_path)))
        assert data["files"][0]["columns"] == 2
        assert data["files"][0]["rows"] == 2

    def test_load_nonexistent_folder(self) -> None:
        data = j(load_csv_folder("/nonexistent/folder"))
        assert data["status"] == "error"
        assert "does not exist" in data["message"]

    def test_load_folder_without_csv(self, tmp_path: Path) -> None:
        data = j(load_csv_folder(str(tmp_path)))
        assert data["status"] == "error"
        assert "No CSV files" in data["message"]

    def test_reload_removes_previous_temp_db(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        first_path = server_module._db_path
        assert first_path and Path(first_path).exists()
        load_csv_folder(str(sample_data_dir))
        assert not Path(first_path).exists()

    def test_list_loaded_tables(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(list_loaded_tables())
        assert {t["name"] for t in data["tables"]} == {"sales", "customers"}

    def test_list_loaded_tables_empty(self) -> None:
        data = j(list_loaded_tables())
        assert data["tables"] == []

    # --- schema / table info -----------------------------------------------

    def test_get_database_schema(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(get_database_schema())
        tables = {t["name"]: t for t in data["tables"]}
        assert tables["sales"]["row_count"] == 3
        assert "price" in [c["name"] for c in tables["sales"]["columns"]]

    def test_get_table_info(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(get_table_info("sales"))
        assert data["status"] == "success"
        assert data["table_name"] == "sales"
        assert data["row_count"] == 3
        assert [c["name"] for c in data["columns"]][:2] == ["date", "product"]
        assert data["sample_data"][0]["product"] == "Widget A"
        assert data["source_csv"].endswith("sales.csv")

    def test_get_table_info_unknown_table(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(get_table_info("nope"))
        assert data["status"] == "error"
        assert set(data["available_tables"]) == {"sales", "customers"}

    # --- queries -------------------------------------------------------------

    def test_execute_sql_query_select(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(execute_sql_query("SELECT * FROM sales"))
        assert data["query_type"] == "SELECT"
        assert data["row_count"] == 3
        assert len(data["data"]) == 3
        assert data["limited"] is False
        assert "product" in data["columns"]

    def test_execute_sql_query_with_limit(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(execute_sql_query("SELECT * FROM sales", limit=2))
        assert data["row_count"] == 2
        assert data["limited"] is True

    def test_execute_sql_query_empty_result(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(execute_sql_query("SELECT * FROM sales WHERE quantity > 1000"))
        assert data["status"] == "success"
        assert data["row_count"] == 0
        assert data["data"] == []
        assert "product" in data["columns"]

    def test_execute_sql_query_with_cte_and_pragma(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(execute_sql_query("WITH s AS (SELECT * FROM sales) SELECT COUNT(*) AS n FROM s"))
        assert data["query_type"] == "WITH"
        assert data["data"] == [{"n": 3}]
        data = j(execute_sql_query("PRAGMA table_info(sales)"))
        assert data["row_count"] == 5

    def test_execute_sql_query_aggregation(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(
            execute_sql_query(
                "SELECT category, COUNT(*) AS count, AVG(price) AS avg_price "
                "FROM sales GROUP BY category"
            )
        )
        assert data["row_count"] == 1
        assert data["data"][0]["count"] == 3

    def test_execute_sql_query_join(self, sample_data_dir: Path) -> None:
        pd.DataFrame(
            {"customer_id": [1, 2, 1], "product": ["A", "B", "A"], "quantity": [10, 5, 8]}
        ).to_csv(sample_data_dir / "sales.csv", index=False)
        load_csv_folder(str(sample_data_dir))
        data = j(
            execute_sql_query(
                "SELECT s.product, c.name FROM sales s "
                "JOIN customers c ON s.customer_id = c.customer_id"
            )
        )
        assert data["row_count"] == 3
        assert data["columns"] == ["product", "name"]

    def test_execute_sql_query_write(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(execute_sql_query("UPDATE sales SET quantity = 0 WHERE product = 'Widget A'"))
        assert data["query_type"] == "UPDATE"
        assert data["rows_affected"] == 2

    def test_execute_sql_query_error(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(execute_sql_query("SELECT * FROM missing_table"))
        assert data["status"] == "error"
        assert "no such table" in data["message"]

    def test_get_query_plan(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(get_query_plan("SELECT * FROM sales WHERE category = 'Electronics'"))
        assert data["status"] == "success"
        assert data["steps"] and "detail" in data["steps"][0]

    # --- index / export / backup -------------------------------------------

    def test_create_index(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(create_index("sales", "category"))
        assert data["status"] == "success"
        assert data["index_name"] == "idx_sales_category"
        assert "sales.category" in data["message"]
        indexes = j(execute_sql_query("PRAGMA index_list(sales)"))
        assert "idx_sales_category" in [r["name"] for r in indexes["data"]]

    def test_create_index_unknown_column(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(create_index("sales", "nope"))
        assert data["status"] == "error"
        assert "price" in data["available_columns"]

    def test_export_table_to_csv(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        output_path = sample_data_dir / "export.csv"
        data = j(export_table_to_csv("sales", str(output_path)))
        assert data["status"] == "success"
        assert data["rows_exported"] == 3
        exported_df = pd.read_csv(output_path, sep=";")
        assert len(exported_df) == 3
        assert "product" in exported_df.columns

    def test_export_table_custom_separator(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        output_path = sample_data_dir / "export_comma.csv"
        j(export_table_to_csv("sales", str(output_path), separator=","))
        assert len(pd.read_csv(output_path).columns) == 5

    def test_backup_database(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        backup_path = sample_data_dir / "backup.db"
        data = j(backup_database(str(backup_path)))
        assert data["status"] == "success"
        with sqlite3.connect(backup_path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0] == 3

    def test_clear_database(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        db_path = server_module._db_path
        data = j(clear_database())
        assert data["tables_removed"] == 2
        assert len(server_module._loaded_tables) == 0
        assert server_module._db_connection is None
        assert db_path and not Path(db_path).exists()

    # --- analysis -------------------------------------------------------------

    def test_get_data_summary(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(get_data_summary("sales"))
        assert data["rows"] == 3
        assert data["columns"] == 5
        numeric = {c["name"] for c in data["numeric_columns"]}
        text = {c["name"] for c in data["text_columns"]}
        assert numeric == {"quantity", "price"}
        assert text == {"date", "product", "category"}
        assert data["data_quality"]["complete_rows"] == 3

    def test_get_data_summary_empty_table(self, tmp_path: Path) -> None:
        (tmp_path / "empty.csv").write_text("a,b\n")
        load_csv_folder(str(tmp_path))
        data = j(get_data_summary("empty"))
        assert data["status"] == "success"
        assert data["rows"] == 0

    def test_get_column_stats_numeric(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(get_column_stats("sales", "price"))
        assert data["total_rows"] == 3
        assert data["null_count"] == 0
        assert data["unique_count"] == 2
        assert data["numeric_stats"]["min"] == 29.99
        assert data["numeric_stats"]["max"] == 49.99
        assert data["most_common_values"][0] == {"value": 29.99, "count": 2, "percentage": 66.7}

    def test_get_column_stats_text(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(get_column_stats("sales", "product"))
        assert data["numeric_stats"] is None

    def test_get_column_stats_unknown_column(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(get_column_stats("sales", "nope"))
        assert data["status"] == "error"

    def test_get_column_stats_empty_table(self, tmp_path: Path) -> None:
        (tmp_path / "empty.csv").write_text("a,b\n")
        load_csv_folder(str(tmp_path))
        data = j(get_column_stats("empty", "a"))
        assert data["status"] == "success"
        assert data["total_rows"] == 0

    def test_analyze_missing_data(self, sample_data_dir: Path) -> None:
        pd.DataFrame(
            {"name": ["Alice", "Bob", None], "age": [25, None, 35], "city": ["NYC", "LA", ""]}
        ).to_csv(sample_data_dir / "missing_data.csv", index=False)
        load_csv_folder(str(sample_data_dir))
        data = j(analyze_missing_data("missing_data"))
        assert data["total_rows"] == 3
        cols = {c["column"]: c for c in data["columns"]}
        assert cols["age"]["null_count"] == 1
        assert cols["name"]["missing_count"] == 1
        assert data["complete_columns"] == []

    def test_find_duplicates(self, sample_data_dir: Path) -> None:
        pd.DataFrame(
            {
                "name": ["Alice", "Bob", "Alice", "Carol"],
                "age": [25, 30, 25, 35],
                "city": ["NYC", "LA", "NYC", "Chicago"],
            }
        ).to_csv(sample_data_dir / "duplicates.csv", index=False)
        load_csv_folder(str(sample_data_dir))
        data = j(find_duplicates("duplicates", "all"))
        assert data["duplicate_groups"] == 1
        assert data["total_duplicate_rows"] == 1
        group = data["top_duplicate_groups"][0]
        assert group["values"] == {"name": "Alice", "age": 25, "city": "NYC"}
        assert group["count"] == 2

    def test_find_duplicates_subset_and_invalid(self, sample_data_dir: Path) -> None:
        load_csv_folder(str(sample_data_dir))
        data = j(find_duplicates("sales", "product"))
        assert data["top_duplicate_groups"][0]["values"] == {"product": "Widget A"}
        assert j(find_duplicates("sales", "nope"))["status"] == "error"

    def test_odd_identifiers(self, tmp_path: Path) -> None:
        """Table and column names with spaces, dashes and quotes must not break SQL."""
        pd.DataFrame({'unit "price"': [1, 2, 2], "my col": ["a", "b", "b"]}).to_csv(
            tmp_path / "my-data file.csv", index=False
        )
        load_csv_folder(str(tmp_path))
        table = "my_data_file"
        for result in [
            get_table_info(table),
            get_column_stats(table, 'unit "price"'),
            find_duplicates(table),
            analyze_missing_data(table),
            get_data_summary(table),
            create_index(table, "my col"),
        ]:
            assert j(result)["status"] == "success", result

    # --- errors ---------------------------------------------------------------

    @pytest.mark.parametrize("tool", ALL_TABLE_TOOLS)
    def test_no_database_loaded_error(self, tool) -> None:  # type: ignore[no-untyped-def]
        data = j(tool())
        assert data["status"] == "error"
        assert "No database loaded" in data["message"]

    @pytest.mark.parametrize(
        "tool",
        [get_table_info, get_data_summary, analyze_missing_data, find_duplicates],
    )
    def test_unknown_table_error(self, sample_data_dir: Path, tool) -> None:  # type: ignore[no-untyped-def]
        load_csv_folder(str(sample_data_dir))
        data = j(tool("nope"))
        assert data["status"] == "error"
        assert "not found" in data["message"]


def test_stdio_stdout_is_clean(tmp_path: Path) -> None:
    """In stdio mode nothing but MCP protocol messages may be written to stdout."""
    (tmp_path / "a.csv").write_text("x,y\n1,2\n")
    init = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    }
    proc = subprocess.run(
        [sys.executable, "-m", "mcp_csv_database.server", str(tmp_path)],
        input=json.dumps(init) + "\n",
        capture_output=True,
        text=True,
        timeout=60,
        env={**__import__("os").environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")},
    )
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert lines, proc.stderr
    for line in lines:
        assert json.loads(line)["jsonrpc"] == "2.0"
    assert "Auto-loading" in proc.stderr


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
