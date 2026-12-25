# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""A timed-out main-thread work item must not execute late.

execute_on_main_thread used to raise TimeoutError while leaving the
item queued, so a mutating tool ran minutes later -- unrequested, and
a second time if the client retried the 504. Cancellation covers
items still queued; an item already running cannot be interrupted.
"""

import queue
import threading

import pytest

from plugin.framework import main_thread


@pytest.fixture
def fake_queue(monkeypatch):
    q = queue.Queue()
    monkeypatch.setattr(main_thread, "_work_queue", q)
    monkeypatch.setattr(main_thread, "_get_async_callback", lambda: object())
    monkeypatch.setattr(main_thread, "_poke_vcl", lambda: None)
    return q


def _run_in_worker(fn, *args, **kwargs):
    outcome = {}

    def target():
        try:
            outcome["result"] = main_thread.execute_on_main_thread(
                fn, *args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - asserted by type below
            outcome["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, outcome


def test_cancel_if_queued_only_before_claim():
    item = main_thread._WorkItem(lambda: None, (), {})
    assert item.claim() is True
    assert item.cancel_if_queued() is False    # already running

    item = main_thread._WorkItem(lambda: None, (), {})
    assert item.cancel_if_queued() is True
    assert item.claim() is False               # cancelled stays cancelled


def test_timed_out_item_never_executes_when_drained(fake_queue):
    called = []
    thread, outcome = _run_in_worker(
        lambda: called.append(True), timeout=0.2)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert isinstance(outcome.get("error"), TimeoutError)
    assert called == []

    # The main thread finally gets to the queued item: it is skipped.
    assert main_thread._process_next_item() is True
    assert called == []
    assert main_thread._process_next_item() is False


def test_normal_item_executes_via_process_next_item(fake_queue):
    thread, outcome = _run_in_worker(lambda: 42, timeout=10)
    # Wait until the worker has queued its item, then "be" the main thread.
    for _ in range(200):
        if not fake_queue.empty():
            break
        threading.Event().wait(0.01)
    assert main_thread._process_next_item() is True
    thread.join(timeout=5)
    assert outcome.get("result") == 42
