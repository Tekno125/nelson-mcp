# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Dispatch UNO calls to the VCL main thread.

The MCP HTTP server runs in daemon threads. UNO is NOT thread-safe:
calling it from a background thread causes black menus, crashes on large
docs, and random corruption.

Solution: use com.sun.star.awt.AsyncCallback.addCallback() to post work
into the VCL event loop. The HTTP thread blocks on a threading.Event
until the main thread has executed the work item and stored the result.

Fallback: if AsyncCallback is unavailable (unit-test, headless without
a toolkit), the function is called directly with a warning.
"""

import logging
import queue
import threading

log = logging.getLogger("nelson.framework.main_thread")


class _WorkItem:
    __slots__ = ("fn", "args", "kwargs", "event", "result", "exception",
                 "_lock", "_cancelled", "_started")

    def __init__(self, fn, args, kwargs):
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.event = threading.Event()
        self.result = None
        self.exception = None
        self._lock = threading.Lock()
        self._cancelled = False
        self._started = False

    def cancel_if_queued(self):
        """Cancel before execution starts; False when already running/done."""
        with self._lock:
            if self._started or self._cancelled:
                return False
            self._cancelled = True
            return True

    def claim(self):
        """Atomically move queued -> running; False when cancelled."""
        with self._lock:
            if self._cancelled:
                return False
            self._started = True
            return True


_work_queue = queue.Queue()

_async_callback_service = None
_callback_instance = None
_init_lock = threading.Lock()
_initialized = False


def _get_async_callback():
    """Lazily create the AsyncCallback UNO service and XCallback instance."""
    global _async_callback_service, _callback_instance, _initialized
    if _initialized:
        return _async_callback_service
    with _init_lock:
        if _initialized:
            return _async_callback_service
        try:
            import uno
            ctx = uno.getComponentContext()
            smgr = ctx.ServiceManager
            _async_callback_service = smgr.createInstanceWithContext(
                "com.sun.star.awt.AsyncCallback", ctx)
            if _async_callback_service is None:
                raise RuntimeError("createInstance returned None")
            _callback_instance = _make_callback_instance()
            log.info("MainThreadExecutor initialized (AsyncCallback ready)")
        except Exception as exc:
            log.warning(
                "AsyncCallback unavailable (%s) — UNO calls will run "
                "in the HTTP thread (legacy behaviour)", exc)
            _async_callback_service = None
            _callback_instance = None
            # A service manager can become ready later during startup. Leave
            # the cache retryable after a failed attempt.
            return None
        _initialized = True
        return _async_callback_service


def _make_callback_instance():
    """Create a UNO XCallback that processes work items one at a time."""
    import unohelper
    from com.sun.star.awt import XCallback

    class _MainThreadCallback(unohelper.Base, XCallback):
        """XCallback that processes ONE item per call.

        Processing one item at a time lets the VCL event loop handle
        other events (redraws, user input) between tool executions.
        """

        def notify(self, _ignored):
            _process_next_item()
            # Re-poke if more items waiting
            if not _work_queue.empty():
                _poke_vcl()

    return _MainThreadCallback()


def _process_next_item():
    """Run one queued item on the calling (main) thread.

    Returns False when the queue was empty. An item cancelled by its
    waiter after a timeout is skipped, never executed: without this,
    a mutating tool whose caller already got a 504 would run late --
    and a second time if the client retried.
    """
    try:
        item = _work_queue.get_nowait()
    except queue.Empty:
        return False
    try:
        if item.claim():
            try:
                item.result = item.fn(*item.args, **item.kwargs)
            except Exception as exc:
                item.exception = exc
        else:
            log.warning("Main-thread work item cancelled after timeout; "
                        "not executed: %s",
                        getattr(item.fn, "__name__", str(item.fn)))
    finally:
        item.event.set()
    return True


def _poke_vcl():
    """Ask the VCL event loop to call our notify() callback."""
    if _async_callback_service is None or _callback_instance is None:
        return
    try:
        import uno
        _async_callback_service.addCallback(
            _callback_instance, uno.Any("void", None))
    except Exception:
        try:
            _async_callback_service.addCallback(_callback_instance, None)
        except Exception:
            pass


def execute_on_main_thread(fn, *args, timeout=30.0, **kwargs):
    """Execute fn(*args, **kwargs) on the LibreOffice main (VCL) thread.

    If already on the main thread, calls directly (avoids deadlock).
    Otherwise blocks the calling thread up to *timeout* seconds.
    Raises TimeoutError if the main thread doesn't process the item in time.
    Re-raises any exception thrown by *fn*.
    """
    # Already on main thread — call directly to avoid deadlock
    if threading.current_thread() is threading.main_thread():
        return fn(*args, **kwargs)

    svc = _get_async_callback()

    if svc is None:
        # Fallback: call directly (not thread-safe).
        return fn(*args, **kwargs)

    item = _WorkItem(fn, args, kwargs)
    _work_queue.put(item)
    _poke_vcl()

    if not item.event.wait(timeout):
        # Prevent a late, unrequested execution when the item is still
        # queued. An item already running cannot be stopped (the UNO
        # call is not interruptible) and will complete on its own.
        cancelled = item.cancel_if_queued()
        log.warning("Main-thread execution of %s timed out after %ss (%s)",
                    getattr(fn, "__name__", str(fn)), timeout,
                    "cancelled before starting" if cancelled
                    else "already running; cannot cancel")
        raise TimeoutError(
            "Main-thread execution of %s timed out after %ss"
            % (getattr(fn, "__name__", str(fn)), timeout))

    if item.exception is not None:
        raise item.exception

    return item.result


def post_to_main_thread(fn):
    """Fire-and-forget: post fn() to the VCL main thread.

    Unlike execute_on_main_thread, does not block or return a result.
    Used for UI updates from background threads.
    """
    svc = _get_async_callback()
    if svc is None:
        fn()
        return

    item = _WorkItem(fn, (), {})
    _work_queue.put(item)
    _poke_vcl()


_off_main_reported = set()


def warn_if_off_main_thread(what):
    """Log a warning, once per call site, when UNO is used off the main thread.

    Touching UNO from Nelson's own threads during startup is how Nelson took
    part in the GitHub #35/#37 deadlock (#2625). `make smoke` fails on this
    warning. Returns True when called off the main thread.
    """
    if threading.current_thread() is threading.main_thread():
        return False
    import traceback
    frames = traceback.extract_stack(limit=6)[:-2]
    site = tuple((f.filename, f.lineno) for f in frames)
    if site not in _off_main_reported:
        _off_main_reported.add(site)
        log.warning("UNO off the main thread: %s from thread %r\n%s", what,
                    threading.current_thread().name,
                    "".join(traceback.format_list(frames)))
    return True
