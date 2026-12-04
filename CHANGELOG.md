# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.9] - 2026-12-04

### Added
- Support for MCP Python SDK 2.x (`MCPServer`) alongside 1.x (`FastMCP`); the dependency is
  now `mcp>=1.2.0,<3`.
- CI tests every Python version against both MCP SDK major versions.

### Changed
- CI uses `actions/checkout@v7` and `actions/setup-python@v7` (Node 24).

## [0.1.8] - 2026-12-04

### Fixed
- **Server failed to start on a fresh install**: the `mcp` dependency was unbounded, so new
  installs pulled MCP SDK 2.x, which removed `mcp.server.fastmcp`. The dependency is now
  pinned to `mcp>=1.2.0,<2`.
- `get_table_info` and `create_index` crashed with `NameError: name 'ET' is not defined`
  (leftover XML code from 0.1.6 after the 0.1.7 JSON refactor).
- In stdio mode the startup banner was printed to stdout, corrupting the MCP protocol stream;
  all logging now goes to stderr.
- `--port` was ignored for the `sse` and `streamable-http` transports; added `--host`.
- `execute_sql_query` returned no rows for `WITH ...` and `PRAGMA` queries.
- `get_data_summary` classified every column as numeric.
- `get_column_stats` reported numeric min/max/average (0.0) for text columns.
- `find_duplicates` printed duplicate groups without column names.
- Division by zero in `get_column_stats` / `get_data_summary` on empty tables.
- Table and column names containing spaces, dashes or quotes broke several tools.
- Reloading a folder leaked the previous temporary database file.

### Changed
- **All 14 tools now return JSON** with a common envelope (`function_results_id`, `status`,
  and `message` on errors). In 0.1.7 the analysis, export, backup and query-plan tools still
  returned plain text.
- `execute_sql_query` always includes `query_type`; empty results return `row_count: 0`
  and `data: []` instead of only a message.
- "Not found" errors include `available_tables` / `available_columns`.
- `export_table_to_csv` accepts a `separator` argument (default `;`).
- `load_csv_folder` returns `status: "error"` when no file could be loaded.
- Package version is now defined once, in `mcp_csv_database.__version__`.

## [0.1.7] - 2025-08-12

### Changed
- Replaced the XML response format from 0.1.6 with JSON for most tools.

### Known issues
- `get_table_info` and `create_index` crash; the server does not start with MCP SDK 2.x.
  Fixed in 0.1.8.

## [0.1.6] - 2025-08-12

### Changed
- **BREAKING**: All MCP tool functions now return structured XML instead of plain text
- Enhanced LLM readability with consistent XML response format
- Added unique `function_results_id` to all tool responses for better tracking

### Added
- Unique identifier generation for all tool responses
- Structured XML output format for all MCP tools
- Enhanced error handling with structured XML responses
- Better parsing capabilities for LLM consumers

### Technical Details
- All tool functions now use `uuid.uuid4()[:8]` for unique identification
- XML structure includes: function_results_id, tool_name, status, and tool-specific data
- Maintains backward compatibility for core functionality
- Improved code formatting with black

## [0.1.5] - 2025-08-11

### Added
- Early version of the structured (XML) tool output released in 0.1.6.

## [0.1.4] - 2025-07-12

Contains the changes prepared as 0.1.3 (that version was tagged but never published to PyPI).

### Changed
- CLI accepts the CSV folder as a positional argument; improved help text.
- Python 3.10+ required.
- CI/CD and type-checking fixes.

## [0.1.2] - 2025-07-12

### Added
- `get_data_summary`, `get_column_stats`, `analyze_missing_data`, `find_duplicates`.

## [0.1.1] - 2025-07-12

### Changed
- Improved CSV separator detection (semicolon, comma, tab) and error handling.

## [0.1.0] - 2025-07-11

### Added
- Initial release of MCP CSV Database Server
- CSV file loading with automatic separator detection
- SQLite database creation and management
- SQL query execution with JSON-formatted results
- Database schema inspection tools
- Table information and statistics
- Index creation for query performance
- Database backup functionality
- CSV export capabilities
- Query execution plan analysis
- Multiple transport support (stdio, SSE, HTTP)
- Command-line interface with configurable options
- Automatic cleanup of temporary files
- Support for table name prefixes
- Comprehensive error handling
- Data analysis prompt template

### Features
- **File Loading**: Load multiple CSV files from a folder with automatic separator detection
- **SQL Queries**: Execute any SQL query (SELECT, INSERT, UPDATE, DELETE, CREATE, etc.)
- **Schema Tools**: View database schema, table information, and column details
- **Performance**: Create indexes and analyze query execution plans
- **Export**: Export tables back to CSV format
- **Transport**: Support for stdio, SSE, and HTTP transports
- **CLI**: Command-line interface with auto-loading capabilities

### Technical Details
- Built with FastMCP framework
- Uses pandas for CSV processing
- SQLite for in-memory database operations
- Temporary file management with automatic cleanup
- JSON-formatted query results
- Comprehensive error handling and validation