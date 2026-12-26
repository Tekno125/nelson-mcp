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


def test_missing_dispatcher_uses_warned_fallback(monkeypatch, caplog):
    class Manager:
        def createInstanceWithContext(self, _name, _ctx):
            raise RuntimeError("no VCL dispatcher")

    fake_uno = SimpleNamespace(getComponentContext=lambda: SimpleNamespace(
        ServiceManager=Manager()))
    worker = SimpleNamespace(name="worker")
    main = SimpleNamespace(name="main")
    monkeypatch.setitem(sys.modules, "uno", fake_uno)
    monkeypatch.setattr(main_thread, "_initialized", False)
    monkeypatch.setattr(main_thread, "_async_callback_service", None)
    monkeypatch.setattr(main_thread, "_callback_instance", None)
    monkeypatch.setattr(main_thread.threading, "current_thread",
                        lambda: worker)
    monkeypatch.setattr(main_thread.threading, "main_thread",
                        lambda: main)

    assert main_thread.execute_on_main_thread(lambda: "fallback") == "fallback"
    assert "UNO calls will run in the HTTP thread" in caplog.text
    assert not main_thread._initialized
