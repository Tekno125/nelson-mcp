# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""The indexer status indicator is created on the main thread.

The indexer runs on a job thread; creating Desktop/frame/status
indicator UNO objects there is the off-main-thread hazard behind
the #35/#37 deadlock class. Creation must happen inside the
posted main-thread callback, not in _statusbar_start itself.
"""

from types import SimpleNamespace

import pytest

from plugin.framework import main_thread, uno_context
from plugin.modules.ai_images import indexer


class FakeStatusBar:
    def __init__(self):
        self.started = None

    def start(self, text, total):
        self.started = (text, total)


class FakeFrame:
    def __init__(self, sb):
        self.sb = sb
        self.created = False

    def createStatusIndicator(self):
        self.created = True
        return self.sb


class FakeDesktop:
    def __init__(self, frame):
        self.frame = frame

    def getCurrentFrame(self):
        return self.frame


def test_statusbar_creation_is_posted_not_run_on_the_job_thread(monkeypatch):
    sb = FakeStatusBar()
    frame = FakeFrame(sb)
    desktop = FakeDesktop(frame)
    ctx = SimpleNamespace(ServiceManager=SimpleNamespace(
        createInstanceWithContext=lambda name, c: desktop))
    posted = []
    monkeypatch.setattr(uno_context, "get_ctx", lambda: ctx)
    monkeypatch.setattr(main_thread, "post_to_main_thread",
                        lambda fn: posted.append(fn))
    monkeypatch.setattr(indexer, "_status_indicator", None)

    indexer._statusbar_start("Pass 1: 0/3", 3)

    assert frame.created is False          # nothing created yet
    assert len(posted) == 1
    posted[0]()                            # simulate the main thread
    assert frame.created is True
    assert sb.started == ("Pass 1: 0/3", 3)
    assert indexer._status_indicator is sb


def test_statusbar_creation_failure_is_swallowed(monkeypatch):
    posted = []
    monkeypatch.setattr(main_thread, "post_to_main_thread",
                        lambda fn: posted.append(fn))

    def boom():
        raise RuntimeError("no ctx")

    monkeypatch.setattr(uno_context, "get_ctx", boom)
    monkeypatch.setattr(indexer, "_status_indicator", None)
    indexer._statusbar_start("x", 1)
    posted[0]()  # must not raise
    assert indexer._status_indicator is None


@pytest.fixture(autouse=True)
def _reset_indicator():
    yield
    indexer._status_indicator = None
