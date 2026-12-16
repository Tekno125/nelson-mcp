# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""MCP JSON-RPC protocol module.

Registers MCP routes with the shared HTTP server.
No server management — that's the http module's job.
Supports custom filtered endpoints for smaller LLMs.
"""

import json
import logging

from plugin.framework.module_base import ModuleBase

log = logging.getLogger("nelson.mcp")

# Tool presets — pre-filled tool lists for common use cases
PRESETS = {
    "writer-edit": [
        "doc_list_open", "doc_info", "nav_outline", "doc_open",
        "doc_create", "doc_save", "doc_close", "text_read",
        "nav_heading_content", "text_find", "text_insert", "text_insert_batch",
        "text_set", "text_set_style", "text_delete", "text_duplicate",
        "image_insert", "link_insert", "table_create", "table_write_cell",
        "batch_execute", "doc_undo", "doc_redo", "nav_resolve",
        "doc_stats",
    ],
    "writer-read": [
        "doc_list_open", "doc_info", "nav_outline", "text_get_range",
        "text_read", "nav_heading_content", "text_find", "text_search",
        "doc_stats", "image_list", "table_list", "table_get", "equation_list",
        "comment_list",
        "nav_resolve", "nav_tree",
    ],
    "calc": [
        "doc_list_open", "doc_info", "doc_open", "doc_create",
        "doc_save", "calc_read_range", "calc_write_range",
        "calc_write_formula", "calc_sheet", "calc_chart", "calc_search",
        "batch_execute", "doc_undo", "doc_redo",
    ],
    "gallery": [
        "gallery_query", "gallery_providers", "gallery_update", "image_insert",
        "image_list", "image_download", "docgallery_list", "docgallery_search",
    ],
    "minimal": [
        "doc_list_open", "doc_info", "doc_open", "doc_create",
        "doc_save", "text_read", "text_insert", "image_insert",
    ],
}


def on_tool_reference():
    """Open the tool reference page in the browser."""
    import webbrowser
    from plugin.main import get_services
    services = get_services()
    if services:
        cfg = services.config.proxy_for("http")
        port = cfg.get("port", 8766)
        webbrowser.open("http://localhost:%s/api/tools" % port)


def on_create_preset():
    """Create a custom endpoint from the selected preset."""
    from plugin.main import get_services
    from plugin.framework.dialogs import msgbox
    from plugin.framework.uno_context import get_ctx

    ctx = get_ctx()
    services = get_services()
    if not services:
        return

    cfg = services.config.proxy_for("mcp")
    preset_name = cfg.get("preset") or "minimal"

    if preset_name not in PRESETS:
        msgbox(ctx, "Nelson", "Unknown preset: %s" % preset_name)
        return

    tools_list = PRESETS[preset_name]
    tools_text = "\n".join(tools_list)

    raw = cfg.get("custom_endpoints") or "[]"
    try:
        items = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError):
        items = []

    items.append({
        "name": preset_name,
        "path": "/mcp/%s" % preset_name.replace("-", "/"),
        "tools": tools_text,
    })
    cfg.set("custom_endpoints", json.dumps(items))
    msgbox(ctx, "Nelson",
           "Endpoint '/mcp/%s' created with %d tools.\n"
           "Reopen Options to see it."
           % (preset_name.replace("-", "/"), len(tools_list)))


class MCPModule(ModuleBase):
    """Exposes tools via MCP JSON-RPC routes on the shared HTTP server."""

    def initialize(self, services):
        from plugin.modules.mcp.active_doc import ActiveDocumentWatcher

        self._services = services
        self._protocol = None
        self._all_protocol = None
        self._routes_registered = False
        # Replaces the 2-second poller: kept up to date by document events
        # on the main thread, read by /health without UNO (#2625, #24).
        self._active_doc = ActiveDocumentWatcher(
            services.document, on_type_change=self._on_doc_type_change,
            on_types_change=self._on_open_types_change)
        services.register_instance("active_document", self._active_doc)

        if services.config.proxy_for(self.name).get("enabled"):
            self._register_routes(services)

        if hasattr(services, "events"):
            services.events.subscribe("config:changed", self._on_config_changed)

    def _on_config_changed(self, **data):
        key = data.get("key", "")
        if not key.startswith("mcp."):
            return
        cfg = self._services.config.proxy_for(self.name)
        enabled = cfg.get("enabled")
        if enabled and not self._routes_registered:
            self._register_routes(self._services)
        elif not enabled and self._routes_registered:
            self._unregister_routes(self._services)

    def _register_routes(self, services):
        from plugin.modules.mcp.protocol import MCPProtocolHandler

        self._protocol = MCPProtocolHandler(services)
        routes = services.http_routes
        p = self._protocol

        # MCP streamable-http (raw — JSON-RPC + custom headers + SSE)
        routes.add("POST", "/mcp", p.handle_mcp_post, raw=True)
        routes.add("GET", "/mcp", p.handle_mcp_sse, raw=True)
        routes.add("DELETE", "/mcp", p.handle_mcp_delete, raw=True)

        # /mcp/all — tools for every document type currently open, not just
        # the active one. Still respects tool execution's per-document gate.
        all_p = MCPProtocolHandler(services, expose_all=True)
        self._all_protocol = all_p
        routes.add("POST", "/mcp/all", all_p.handle_mcp_post, raw=True)
        routes.add("GET", "/mcp/all", all_p.handle_mcp_sse, raw=True)
        routes.add("DELETE", "/mcp/all", all_p.handle_mcp_delete, raw=True)

        # Legacy SSE transport (raw — streaming)
        routes.add("POST", "/sse", p.handle_sse_post, raw=True)
        routes.add("POST", "/messages", p.handle_sse_post, raw=True)
        routes.add("GET", "/sse", p.handle_sse_stream, raw=True)

        # Health / readiness probe (raw — custom JSON response), replacing
        # the http module's plain one.
        routes.remove("GET", "/health")
        routes.add("GET", "/health", p.handle_health, raw=True)

        # Tool reference page (HTML)
        routes.add("GET", "/api/tools", p.handle_tool_reference, raw=True)

        self._routes_registered = True
        self._custom_routes = []
        log.info("MCP routes registered")

        # Register custom filtered endpoints
        self._register_custom_endpoints(services)


    def _register_custom_endpoints(self, services):
        """Register custom filtered MCP endpoints from config."""
        cfg = services.config.proxy_for(self.name)
        raw = cfg.get("custom_endpoints") or "[]"
        try:
            endpoints = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError):
            return
        if not isinstance(endpoints, list):
            return

        routes = services.http_routes

        for ep in endpoints:
            name = ep.get("name", "")
            path = ep.get("path", "")
            if not path or not path.startswith("/mcp/"):
                continue
            if not ep.get("enabled", True):
                continue

            # Parse tool filter from textarea (one per line, # comments)
            tools_text = ep.get("tools", "")
            tool_filter = set()
            for line in tools_text.strip().split("\n"):
                line = line.strip()
                if line and not line.startswith("#"):
                    tool_filter.add(line)

            raw_all = ep.get("expose_all", False)
            expose_all = (raw_all.strip().lower() in ("true", "1", "yes", "on")
                          if isinstance(raw_all, str) else bool(raw_all))
            if not tool_filter and not expose_all:
                continue  # skip endpoints with no tools and no all flag

            # Create a filtered protocol handler
            from plugin.modules.mcp.protocol import MCPProtocolHandler
            handler = MCPProtocolHandler(services,
                                         tool_filter=tool_filter,
                                         expose_all=expose_all)

            routes.add("POST", path, handler.handle_mcp_post, raw=True)
            routes.add("GET", path, handler.handle_mcp_sse, raw=True)
            routes.add("DELETE", path, handler.handle_mcp_delete, raw=True)
            self._custom_routes.append(path)
            log.info("Custom MCP endpoint: %s (%s, %s tools, expose_all=%s)",
                     path, name,
                     len(tool_filter) if tool_filter else "all",
                     expose_all)

    def start(self, services):
        """Main thread: listen to document events for the active document."""
        from plugin.framework.uno_context import get_ctx
        try:
            self._active_doc.register(get_ctx())
        except Exception:
            log.exception("Active document watcher not registered")

    def _on_doc_type_change(self, doc_type):
        """The active document type changed: SSE clients refetch tools/list,
        since the tool set is filtered by document type (#24)."""
        self._notify_tools_changed("Active doc type -> %s" % doc_type)

    def _on_open_types_change(self, doc_types):
        """The set of open document types changed: /mcp/all's tool list did too."""
        self._notify_tools_changed(
            "Open doc types -> %s" % sorted(doc_types))

    def _notify_tools_changed(self, reason):
        from plugin.modules.mcp.protocol import (
            broadcast_notification, _sse_has_clients)
        if not _sse_has_clients():
            return
        n = broadcast_notification("notifications/tools/list_changed")
        log.info("%s; notified %d MCP client(s)", reason, n)

    def _unregister_routes(self, services):
        routes = services.http_routes
        for method, path in [
            ("POST", "/mcp"), ("GET", "/mcp"), ("DELETE", "/mcp"),
            ("POST", "/mcp/all"), ("GET", "/mcp/all"),
            ("DELETE", "/mcp/all"),
            ("POST", "/sse"), ("POST", "/messages"), ("GET", "/sse"),
            ("GET", "/health"), ("GET", "/api/tools"),
        ]:
            routes.remove(method, path)
        # Unregister custom endpoints
        for path in getattr(self, "_custom_routes", []):
            for method in ("POST", "GET", "DELETE"):
                routes.remove(method, path)
        self._custom_routes = []
        self._routes_registered = False
        self._protocol = None
        self._all_protocol = None
        log.info("MCP routes unregistered")

    def shutdown(self):
        self._active_doc.unregister()
        if self._routes_registered:
            try:
                self._unregister_routes(self._services)
            except Exception:
                log.exception("Error unregistering MCP routes")
