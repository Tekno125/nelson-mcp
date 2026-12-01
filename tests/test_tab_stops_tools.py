# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from plugin.modules.writer.tools import tab_stops as t


class Struct:
    pass


class Enum:
    def __init__(self, type_name, value):
        self.typeName = type_name
        self.value = value


class AnyValue:
    def __init__(self, type_name, value):
        self.typeName = type_name
        self.value = value


def any_factory(type_name, value):
    return AnyValue(type_name, value)


def factory(name):
    item = Struct()
    item.uno_type = name
    return item


def enum_factory(type_name, value):
    return Enum(type_name, value)


def tab(position_mm, align="left", fill_char=" ", decimal_char="."):
    return {"position_mm": position_mm, "align": align,
            "fill_char": fill_char, "decimal_char": decimal_char}


def test_build_tab_stop_uses_mm_and_alignment_enum():
    stop = t.build_tab_stop(tab(20, "right", ".", ","), factory, enum_factory)
    assert stop.uno_type == "com.sun.star.style.TabStop"
    assert stop.Position == 2000
    assert stop.Alignment.typeName == "com.sun.star.style.TabAlign"
    assert stop.Alignment.value == "RIGHT"
    assert stop.FillChar == "." and stop.DecimalChar == ","


def test_wrap_tab_stops_and_char_value():
    wrapped = t.wrap_tab_stops([1, 2], any_factory)
    assert wrapped.typeName == "[]com.sun.star.style.TabStop"
    assert wrapped.value == (1, 2)
    assert t.char_value(Enum("com.sun.star.lang.Char", ".")) == "."
    assert t.char_value(".") == "."


def test_build_tab_stop_defaults_and_validation():
    stop = t.build_tab_stop({"position_mm": 12.75}, factory, enum_factory)
    assert stop.Position == 1275
    assert stop.Alignment.value == "LEFT"
    assert stop.FillChar == " " and stop.DecimalChar == "."
    for bad in (
            {"align": "middle"},
            {"position_mm": -1},
            {"position_mm": 10, "fill_char": ".."},
            {"position_mm": 10, "decimal_char": ""},
            "not an object"):
        try:
            t.build_tab_stop(bad, factory, enum_factory)
            assert False, "accepted %r" % (bad,)
        except ValueError as e:
            assert e.args[0]


def test_build_tab_stops_sorts_and_can_clear():
    stops = t.build_tab_stops(
        [tab(60, "center"), tab(20, "right")], factory, enum_factory)
    assert [s.Position for s in stops] == [2000, 6000]
    assert t.build_tab_stops([], allow_empty=True) == []
    for bad in (None, []):
        try:
            t.build_tab_stops(bad, factory, enum_factory)
            assert False
        except ValueError:
            pass


def test_read_tab_stops_handles_enum_and_ordinal_alignment():
    first = factory("TabStop")
    first.Position = 1250
    first.Alignment = enum_factory("com.sun.star.style.TabAlign", "CENTER")
    first.FillChar = "."
    first.DecimalChar = ","
    second = factory("TabStop")
    second.Position = 5000
    second.Alignment = 3
    paragraph = FakeParagraph({"ParaTabStops": (second, first)})
    assert t.read_tab_stops(paragraph) == [
        {"position_mm": 12.5, "align": "center",
         "fill_char": ".", "decimal_char": ","},
        {"position_mm": 50.0, "align": "decimal",
         "fill_char": " ", "decimal_char": "."},
    ]
    assert t.read_tab_stops(FakeParagraph({})) == []


def test_tab_index_validation():
    assert t.tab_index(0, 2) == 0
    for bad in (None, -1, 2, True, 1.0):
        try:
            t.tab_index(bad, 2)
            assert False, "accepted %r" % (bad,)
        except ValueError:
            pass


class Info:
    def hasPropertyByName(self, name):
        return name == "ParaStyleName"


class FakeParagraph:
    def __init__(self, values):
        self.values = values
        self.writes = 0

    def getPropertySetInfo(self):
        return Info()

    def getPropertyValue(self, name):
        return self.values.get(name)

    def setPropertyValue(self, name, value):
        self.writes += 1
        # UNO unwraps Any on the way into the document.
        self.values[name] = value.value if isinstance(value, AnyValue) \
            else value


class FakeDocumentService:
    def __init__(self, paragraph):
        self.paragraph = paragraph

    def find_paragraph_element(self, doc, index):
        return self.paragraph, index

    def resolve_locator(self, doc, locator):
        return {"para_index": 0} if locator == "bookmark:x" else None


class FakeServices:
    def __init__(self, paragraph):
        self.document = FakeDocumentService(paragraph)


class FakeCtx:
    def __init__(self, paragraph):
        self.doc = None
        self.services = FakeServices(paragraph)


def test_tool_metadata_and_mutation():
    tool = t.TextTabStops()
    assert tool.name == "text_tab_stops"
    assert tool.doc_types == ["writer"]
    assert tool.detects_mutation(action="set") is True
    assert tool.detects_mutation(action="add") is True
    assert tool.detects_mutation(action="remove") is True
    assert tool.detects_mutation(action="get") is False
    ok, error = tool.validate(paragraph_index=0, action="get")
    assert ok is True and error is None
    ok, error = tool.validate(action="restart")
    assert ok is False and "Allowed" in error
    ok, error = tool.validate(paragraph_indices=[0, 1])
    assert ok is False and "paragraph_indices" in error


def test_execute_set_add_remove_get_and_clear():
    paragraph = FakeParagraph({})
    ctx = FakeCtx(paragraph)
    tool = t.TextTabStops()
    tool.factory = factory
    tool.enum_factory = enum_factory
    tool.any_factory = any_factory

    got = tool.execute(ctx, paragraph_index=0, action="get")
    assert got["status"] == "ok" and got["after"] == []
    assert paragraph.writes == 0

    set_result = tool.execute(
        ctx, paragraph_index=0, action="set",
        tabs=[tab(60, "right", "."), tab(20, "left")])
    assert set_result["status"] == "ok"
    assert [x["position_mm"] for x in set_result["after"]] == [20.0, 60.0]
    assert set_result["after"][1]["align"] == "right"
    assert isinstance(paragraph.values["ParaTabStops"], tuple)

    added = tool.execute(ctx, paragraph_index=0, action="add",
                         tabs=[tab(100, "center")])
    assert [x["position_mm"] for x in added["after"]] == [20.0, 60.0, 100.0]
    assert [x["align"] for x in added["after"]] == [
        "left", "right", "center"]

    removed = tool.execute(ctx, paragraph_index=0, action="remove", index=1)
    assert [x["position_mm"] for x in removed["after"]] == [20.0, 100.0]
    assert removed["before"] == added["after"]

    cleared = tool.execute(ctx, paragraph_index=0, action="set", tabs=[])
    assert cleared["after"] == [] and cleared["count"] == 0
    assert paragraph.values["ParaTabStops"] == ()

    via_locator = tool.execute(ctx, locator="bookmark:x", action="get")
    assert via_locator["paragraph_index"] == 0


def test_execute_errors_are_explicit():
    paragraph = FakeParagraph({"ParaTabStops": (
        t.build_tab_stop(tab(20), factory, enum_factory),)})
    ctx = FakeCtx(paragraph)
    tool = t.TextTabStops()
    tool.factory = factory
    tool.enum_factory = enum_factory
    tool.any_factory = any_factory
    no_target = tool.execute(ctx, action="get")
    assert no_target["status"] == "error" and "locator" in no_target["message"]
    out_of_range = tool.execute(ctx, paragraph_index=0, action="remove",
                                index=1)
    assert out_of_range["status"] == "error" and "out of range" in \
        out_of_range["message"]
    bad_align = tool.execute(ctx, paragraph_index=0, action="set",
                             tabs=[tab(10, "middle")])
    assert bad_align["status"] == "error" and "align" in bad_align["message"]
    multi = tool.execute(ctx, paragraph_index=0, action="set",
                         tabs=[tab(10)], paragraph_indices=[0])
    assert multi["status"] == "error"
    assert paragraph.values["ParaTabStops"] is not None
    bad_action = tool.execute(ctx, paragraph_index=0, action="restart")
    assert bad_action["status"] == "error"
