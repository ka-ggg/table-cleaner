"""Dify tool: inspect an uploaded CSV or XLSX table without modifying it."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools import _adapter


class InspectTableTool(Tool):
    """Inspect table quality and return an English Markdown report plus JSON."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        try:
            text, payload = _adapter.inspect_table(tool_parameters)
        except _adapter.PluginError as exc:
            yield self.create_text_message(f"Error: {exc.message}")
            yield self.create_json_message({"error": {"code": exc.code, "message": exc.message}})
            return
        except Exception:
            message = "The table could not be processed unexpectedly."
            yield self.create_text_message(f"Error: {message}")
            yield self.create_json_message({"error": {"code": "unexpected_error", "message": message}})
            return
        yield self.create_text_message(text)
        yield self.create_json_message(payload)
