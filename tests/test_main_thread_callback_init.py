# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""AsyncCallback initialization can retry after startup-time failures."""

import sys
from types import SimpleNamespace

from plugin.framework import main_thread


def test_async_callback_retries_after_service_creation_recovers(monkeypatch):
    attempts = []

    class Manager:
        def createInstanceWithContext(self, _name, _ctx):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("not ready")
            return "callback-service"

    fake_uno = SimpleNamespace(getComponentContext=lambda: SimpleNamespace(
        ServiceManager=Manager()))
    monkeypatch.setitem(sys.modules, "uno", fake_uno)
    monkeypatch.setattr(main_thread, "_initialized", False)
    monkeypatch.setattr(main_thread, "_async_callback_service", None)
    monkeypatch.setattr(main_thread, "_callback_instance", None)
    monkeypatch.setattr(main_thread, "_make_callback_instance", lambda: "x")

    assert main_thread._get_async_callback() is None
    assert main_thread._initialized is False
    assert main_thread._get_async_callback() == "callback-service"
    assert main_thread._initialized is True
    assert len(attempts) == 2
