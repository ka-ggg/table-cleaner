"""Tool provider registration for the Table Cleaner plugin."""

from __future__ import annotations

from typing import Any

from dify_plugin import ToolProvider


class TableCleanerProvider(ToolProvider):
    """Provide the inspect_table and clean_table tools; no credentials are required."""

    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        return None
