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
import os
from datetime import datetime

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
    # Issue #3: every Writer tool family, by wildcard, so new tools in a
    # family are covered without editing this list. Creating this preset
    # also sets compact=true (see on_create_preset): parameter
    # descriptions are omitted for non-core tools (tool descriptions
    # stay full), and tool_info is added by the protocol handler — it
    # is deliberately not listed here.
    "writer-compact": [
        "doc_*", "text_*", "table_*", "nav_*", "style_*", "comment_*",
        "change_*", "bookmark_*", "section_*", "header_footer_*",
        "link_*", "image_*", "frame_*", "equation_*", "batch_*",
        "summary_*",
    ],
    # Every tool of every open document type, recreating the former
    # built-in /mcp/all route (removed upstream). Creating this preset
    # also sets open_documents=true (see on_create_preset); the single
    # "*" wildcard matches every tool name, so new tools are covered
    # automatically and the user never has to list tools by hand.
    "all": [
        "*",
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


def parse_tool_lines(tools_text):
    """Tool names (or family patterns) from an endpoint's textarea.

    One per line; '#' starts a comment, and only the first word counts, so
    a preset line such as '# table_*  (table tools)' works once uncommented.
    """
    names = set()
    for line in (tools_text or "").splitlines():
        words = line.split("#", 1)[0].split()
        if words:
            names.add(words[0])
    return names


def _flag(value):
    """A checkbox value, as stored (bool) or typed by hand ('true')."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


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
    """Add an endpoint for the selected preset to the pending list.

    Inside the Options dialog the entry is appended to the dialog's
    Custom MCP Endpoints list — visible and selected immediately,
    saved only when the user clicks OK/Apply, discarded on Cancel,
    exactly like the list's own Add button. Outside a dialog (no
    live list_detail state) it falls back to writing the registry
    immediately, as before.
    """
    from plugin.main import get_services
    from plugin.framework.dialogs import current_dialog, msgbox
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
    path = "/mcp/%s" % preset_name.replace("-", "/")
    item = {
        "name": preset_name,
        "path": path,
        "tools": tools_text,
        # Explicit, like _ld_on_add's defaults: without it the list
        # label (built from raw values) lacks "True" even though the
        # editor checkbox shows the schema default, until some later
        # save materializes the key.
        "enabled": True,
        "compact": preset_name == "writer-compact",
        "open_documents": preset_name == "all",
    }

    # Dialog-local path: append and refresh first, popup afterwards.
    # current_dialog comes from framework.dialogs (shared storage):
    # options_handler is loaded by LO as a separate top-level module,
    # so context stored there would be invisible here and this would
    # silently fall back to the immediate registry write below.
    handler, _window = current_dialog()
    if handler is not None:
        result = handler._ld_append_item("mcp.custom_endpoints", item)
        if result is not None:
            _idx, created = result
            if created:
                msgbox(ctx, "Nelson",
                       "Endpoint '%s' added to the Custom MCP Endpoints "
                       "list with %d tool line(s).\n"
                       "Click OK or Apply in Options to save it."
                       % (path, len(tools_list)))
            else:
                msgbox(ctx, "Nelson",
                       "Endpoint '%s' is already in the Custom MCP "
                       "Endpoints list; it has been selected." % path)
            return

    # Fallback (no dialog): persist immediately, as before.
    raw = cfg.get("custom_endpoints") or "[]"
    try:
        items = json.loads(raw) if isinstance(raw, str) else raw
    except (json.JSONDecodeError, TypeError):
        items = []

    if any(isinstance(e, dict) and e.get("path") == path for e in items):
        msgbox(ctx, "Nelson",
               "Endpoint '%s' is already registered; nothing was added."
               % path)
        return

    items.append(item)
    cfg.set("custom_endpoints", json.dumps(items))
    msgbox(ctx, "Nelson",
           "Endpoint '%s' created with %d tools.\n"
           "Reopen Options to see it."
           % (path, len(tools_list)))


def _write_reset_backup(snapshot, directory=None):
    """Persist the changed settings about to be reset; return the path.

    Only changed keys are written, to a timestamped JSON file in the
    user home by default. Raises OSError on failure so the caller can
    abort the reset rather than overwrite values without a backup.
    The file can hold tokens from changed keys — treat it as secret.
    """
    directory = directory or os.path.expanduser("~")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    base = os.path.join(directory, "nelson-config-backup-%s" % stamp)
    suffix = 0
    while True:
        path = "%s%s.json" % (base, "" if suffix == 0 else "-%d" % suffix)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            suffix += 1
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(snapshot, fh, indent=2, sort_keys=True, default=str)
        fh.write("\n")
    return path


def on_reset_defaults():
    """Options button: back up changed settings, then reset all to defaults.

    The Yes/No confirmation is the button field's ``confirm`` text,
    shown by the Options handler before this runs. The reset goes
    through ConfigService (LO registry commits, like the dialog
    itself) — never by editing profile files directly, which makes
    LibreOffice rewrite its registry and lose other settings.
    """
    from plugin.main import get_services
    from plugin.framework.dialogs import msgbox
    from plugin.framework.uno_context import get_ctx

    ctx = get_ctx()
    services = get_services()
    if not services:
        return
    cfg = services.config
    try:
        snapshot = cfg.pending_reset()
    except Exception:
        log.exception("Reset check failed")
        msgbox(ctx, "Nelson",
               "Could not read current settings; nothing was reset.")
        return
    if not snapshot:
        msgbox(ctx, "Nelson",
               "All Nelson settings are already at their defaults.")
        return
    try:
        backup_path = _write_reset_backup(snapshot)
    except OSError:
        log.exception("Reset backup failed; aborting reset")
        msgbox(ctx, "Nelson",
               "Could not save a backup of your current settings; "
               "nothing was reset.")
        return
    try:
        changed = cfg.reset_defaults(snapshot=snapshot)
    except Exception:
        log.exception("Reset failed after backup")
        msgbox(ctx, "Nelson",
               "Reset failed. Your previous values are backed up at:\n%s"
               % backup_path)
        return
    msgbox(ctx, "Nelson",
           "Reset %d Nelson setting(s) to their defaults.\n"
           "Backup of previous values: %s\n"
           "Note: HTTP port/host changes apply after toggling the HTTP "
           "Server or restarting LibreOffice."
           % (len(changed), backup_path))


class MCPModule(ModuleBase):
    """Exposes tools via MCP JSON-RPC routes on the shared HTTP server."""

    def initialize(self, services):
        from plugin.modules.mcp.active_doc import ActiveDocumentWatcher

        self._services = services
        self._protocol = None
        self._routes_registered = False
        self._custom_routes = []
        self._open_documents_endpoints = False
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
        # One setting (key=) or a batch from the Options dialog (changes=).
        keys = {data.get("key") or ""}
        keys.update(c.get("key", "") for c in data.get("changes") or ())
        keys = {k for k in keys if k.startswith("mcp.")}
        if not keys:
            return
        key = "mcp.custom_endpoints" if "mcp.custom_endpoints" in keys \
            else next(iter(keys))
        cfg = self._services.config.proxy_for(self.name)
        enabled = cfg.get("enabled")
        if enabled and not self._routes_registered:
            self._register_routes(self._services)
        elif not enabled and self._routes_registered:
            self._unregister_routes(self._services)
        elif key == "mcp.custom_endpoints" and self._routes_registered:
            # Register replacements before removing old paths. Each route
            # key is atomically replaced by HttpRouteRegistry.add(), so an
            # in-flight HTTP lookup sees either the old or new handler, not
            # a temporary 404. Remove paths omitted from the new config last.
            old_paths = list(self._custom_routes)
            self._custom_routes = []
            self._register_custom_endpoints(self._services)
            # Registration records the complete new path set. Existing paths
            # have already been replaced in place; remove only stale paths.
            self._custom_routes = list(dict.fromkeys(self._custom_routes))
            for path in set(old_paths) - set(self._custom_routes):
                for method in ("POST", "GET", "DELETE"):
                    self._services.http_routes.remove(method, path)

    def _register_routes(self, services):
        from plugin.modules.mcp.protocol import MCPProtocolHandler

        self._protocol = MCPProtocolHandler(services)
        routes = services.http_routes
        p = self._protocol

        # MCP streamable-http (raw — JSON-RPC + custom headers + SSE)
        routes.add("POST", "/mcp", p.handle_mcp_post, raw=True)
        routes.add("GET", "/mcp", p.handle_mcp_sse, raw=True)
        routes.add("DELETE", "/mcp", p.handle_mcp_delete, raw=True)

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

        # Register custom filtered endpoints. Registration isolates
        # each entry (see _register_custom_endpoints); this wrap is the
        # safety net so malformed config data can never take the
        # built-in routes -- or module initialization -- down with it.
        try:
            self._register_custom_endpoints(services)
        except Exception:
            log.exception("Custom MCP endpoints failed to register; "
                          "built-in routes are unaffected")


    def _register_custom_endpoints(self, services):
        """Register custom filtered MCP endpoints from config.

        Each entry is isolated: a malformed entry is logged and skipped
        (with any routes it half-registered rolled back), never taking
        the remaining entries -- or module initialization -- down with
        it. Config data is user-editable, so it is treated as hostile
        to the registration pass, if not to the process.
        """
        cfg = services.config.proxy_for(self.name)
        raw = cfg.get("custom_endpoints") or "[]"
        try:
            endpoints = json.loads(raw) if isinstance(raw, str) else raw
        except (json.JSONDecodeError, TypeError) as e:
            log.warning("Ignoring malformed mcp.custom_endpoints config "
                        "(%s); no custom endpoints registered.", e)
            return
        if not isinstance(endpoints, list):
            log.warning("Ignoring mcp.custom_endpoints config: expected "
                        "a list, got %s; no custom endpoints registered.",
                        type(endpoints).__name__)
            return

        routes = services.http_routes
        self._open_documents_endpoints = False
        registered_paths = set()

        for index, ep in enumerate(endpoints):
            name = ep.get("name", "") if isinstance(ep, dict) else ""
            path = ep.get("path", "") if isinstance(ep, dict) else ""
            added = []
            try:
                if not isinstance(ep, dict):
                    raise ValueError(
                        "entry %d is not an object" % index)
                if (not isinstance(path, str) or not path
                        or not path.startswith("/mcp/")
                        or any(c.isspace() for c in path)
                        or "?" in path or "#" in path):
                    log.warning("Skipping custom MCP endpoint %r: path %r "
                                "must start with /mcp/ and contain no "
                                "spaces, '?' or '#'", name, path)
                    continue
                if not _flag(ep.get("enabled", True)):
                    log.warning("Skipping custom MCP endpoint %r (%s): "
                                "disabled", name, path)
                    continue

                tools_raw = ep.get("tools", "")
                if isinstance(tools_raw, (list, tuple)):
                    if not all(isinstance(x, str) for x in tools_raw):
                        raise ValueError("tools entries must be strings")
                    tools_text = "\n".join(tools_raw)
                elif tools_raw is None or isinstance(tools_raw, str):
                    tools_text = tools_raw or ""
                else:
                    raise ValueError(
                        "tools must be text or a list of tool names")
                tool_filter = parse_tool_lines(tools_text)
                if not tool_filter:
                    # No tool lines: the endpoint is not registered at all
                    # (its routes 404). Logged, not silent, so a half-filled
                    # entry is diagnosable from nelson.log alone; a preset
                    # pre-fills the list so this needs no hand-typing.
                    log.warning("Skipping custom MCP endpoint %r (%s): no "
                                "tool lines — not registered; use a preset "
                                "to pre-fill the tool list", name, path)
                    continue

                if path in registered_paths:
                    log.warning("Skipping duplicate custom MCP endpoint "
                                "%r (%s): path already registered",
                                name, path)
                    continue

                # Old configs used "expose_all"; read it as an alias so an
                # endpoint does not silently disappear after the upgrade.
                open_documents = _flag(
                    ep.get("open_documents", ep.get("expose_all", False)))
                compact = _flag(ep.get("compact", False))

                # Create a filtered protocol handler
                from plugin.modules.mcp.protocol import MCPProtocolHandler
                handler = MCPProtocolHandler(services,
                                             tool_filter=tool_filter,
                                             open_documents=open_documents,
                                             compact=compact)

                route_group = [
                    ("POST", path, handler.handle_mcp_post, True, False),
                    ("GET", path, handler.handle_mcp_sse, True, False),
                    ("DELETE", path, handler.handle_mcp_delete, True, False),
                ]
                routes.add_many(route_group)
                added.extend(("POST", "GET", "DELETE"))
            except Exception as e:
                for method in added:
                    routes.remove(method, path)
                log.warning("Skipping custom MCP endpoint %r (%s): %s",
                            name, path, e)
                continue

            # Commit endpoint state only after every route landed.
            self._open_documents_endpoints |= open_documents
            self._custom_routes.append(path)
            registered_paths.add(path)
            log.info("Custom MCP endpoint: %s (%s, %d tool lines%s%s)",
                     path, name, len(tool_filter),
                     ", every open document type" if open_documents else "",
                     ", compact descriptions" if compact else "")

    def _unregister_custom_endpoints(self, services):
        routes = services.http_routes
        for path in self._custom_routes:
            for method in ("POST", "GET", "DELETE"):
                routes.remove(method, path)
        self._custom_routes = []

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
        """A document of another type was opened or closed: endpoints that
        list every open type have a new tool list."""
        if not self._open_documents_endpoints:
            return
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
            ("POST", "/sse"), ("POST", "/messages"), ("GET", "/sse"),
            ("GET", "/health"), ("GET", "/api/tools"),
        ]:
            routes.remove(method, path)
        # /health is the HTTP module's always-on probe: restore its
        # plain handler so disabling MCP does not start 404ing it.
        from plugin.framework.http_server import plain_health
        routes.add("GET", "/health", plain_health)
        self._unregister_custom_endpoints(services)
        self._routes_registered = False
        self._protocol = None
        log.info("MCP routes unregistered")

    def shutdown(self):
        self._active_doc.unregister()
        if self._routes_registered:
            try:
                self._unregister_routes(self._services)
            except Exception:
                log.exception("Error unregistering MCP routes")
