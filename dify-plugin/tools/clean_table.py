"""Dify tool: clean an uploaded CSV or XLSX table with explicit rules and return a file."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools import _adapter


class CleanTableTool(Tool):
    """Apply deterministic cleaning rules and return the cleaned file, report, and JSON."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        try:
            outcome = _adapter.clean_table(tool_parameters)
        except _adapter.PluginError as exc:
            yield self.create_text_message(f"Error: {exc.message}")
            yield self.create_json_message({"error": {"code": exc.code, "message": exc.message}})
            return
        except Exception:
            message = "The table could not be processed unexpectedly."
            yield self.create_text_message(f"Error: {message}")
            yield self.create_json_message({"error": {"code": "unexpected_error", "message": message}})
            return
        yield self.create_blob_message(
            outcome.blob,
            meta={"mime_type": outcome.mime_type, "file_name": outcome.filename},
        )
        yield self.create_text_message(outcome.text)
        yield self.create_json_message(outcome.payload)
