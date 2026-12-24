# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""batch_execute invalidates the document cache between mutating steps.

Regression for the pre-batch cache trap: a step after an insertion used
to resolve its paragraph index through the cached pre-batch ranges and
edit the wrong paragraph, while the batch reported success.
"""

from types import SimpleNamespace

from plugin.modules.batch.tools.batch import ExecuteBatch


class FakeTool:
    def __init__(self, name, mutates=True, result=None, action_sensitive=False):
        self.name = name
        self.is_mutation = mutates
        self._result = result or {"status": "ok"}
        self._action_sensitive = action_sensitive
        self.calls = []

    def validate(self, **_kwargs):
        return True, None

    def detects_mutation(self, **kwargs):
        if self._action_sensitive:
            return kwargs.get("action", "apply") != "get"
        return self.is_mutation

    def execute(self, _ctx, **kwargs):
        self.calls.append(kwargs)
        return dict(self._result)


class FakeRegistry:
    def __init__(self, tools, aliases=None, alias_args=None, events=None):
        self._tools = tools
        self._aliases = aliases or {}
        self._alias_args = alias_args or {}
        self.events = events if events is not None else []
        self.batch_mode = False

    def get(self, name):
        if name in self._tools:
            return self._tools[name]
        target = self._aliases.get(name)
        return self._tools.get(target) if target else None

    def alias_args(self, name):
        return self._alias_args.get(name) or {}

    def execute(self, tool_name, ctx, **kwargs):
        self.events.append(("exec", tool_name))
        tool = self.get(tool_name)
        return tool.execute(ctx, **kwargs)


class FakeDocumentService:
    def __init__(self, events):
        self.events = events

    def invalidate_cache(self, _doc):
        self.events.append(("invalidate",))


class FakeServices:
    def __init__(self, registry, document):
        self.tools = registry
        self._document = document

    def get(self, name):
        return self._document if name == "document" else None


def _ctx(registry, document):
    return SimpleNamespace(
        doc=object(), doc_type="writer",
        services=FakeServices(registry, document))


def _batch(ctx, operations, **extra):
    return ExecuteBatch().execute(ctx, operations=operations, **extra)


def test_cache_invalidated_between_mutating_steps_only():
    events = []
    registry = FakeRegistry({
        "fake_insert": FakeTool("fake_insert"),
        "fake_read": FakeTool("fake_read", mutates=False),
    }, events=events)
    ctx = _ctx(registry, FakeDocumentService(events))

    result = _batch(ctx, [
        {"tool": "fake_insert"},
        {"tool": "fake_read"},
        {"tool": "fake_insert"},
    ])

    assert result["status"] == "ok"
    assert events == [
        ("exec", "fake_insert"),
        ("invalidate",),          # between step 1 and 2 (mutating step)
        ("exec", "fake_read"),    # read: no invalidation after it
        ("exec", "fake_insert"),
        ("invalidate",),          # the finally-block invalidation
    ]


def test_failed_mutating_step_still_invalidates_before_the_next():
    events = []
    registry = FakeRegistry({
        "fake_flaky": FakeTool(
            "fake_flaky", result={"status": "error", "message": "boom"}),
        "fake_insert": FakeTool("fake_insert"),
    }, events=events)
    ctx = _ctx(registry, FakeDocumentService(events))

    result = _batch(ctx, [
        {"tool": "fake_flaky"},
        {"tool": "fake_insert"},
    ], stop_on_error=False)

    assert result["completed"] == 2
    assert events == [
        ("exec", "fake_flaky"),
        ("invalidate",),          # partial mutation may have landed
        ("exec", "fake_insert"),
        ("invalidate",),          # finally
    ]


def test_alias_pinned_arguments_determine_mutation():
    events = []
    merged = FakeTool("fake_merged", action_sensitive=True)
    registry = FakeRegistry(
        {"fake_merged": merged, "fake_read": FakeTool("fake_read", mutates=False)},
        aliases={"fake_alias": "fake_merged"},
        alias_args={"fake_alias": {"action": "apply"}},
        events=events)
    ctx = _ctx(registry, FakeDocumentService(events))

    # The caller asks for action="get" by the alias name, but the pinned
    # alias arguments win in the registry -- and must win here too.
    result = _batch(ctx, [
        {"tool": "fake_alias", "args": {"action": "get"}},
        {"tool": "fake_read"},
    ])

    assert result["status"] == "ok"
    assert events[1] == ("invalidate",)
