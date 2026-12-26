# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from plugin.modules.writer.tools import table_border as t


class Struct:
    pass


def factory(name):
    item = Struct()
    item.uno_type = name
    return item


def test_line_style_mapping():
    assert t.parse_line_style("solid") == 0
    assert t.parse_line_style("dotted") == 1
    assert t.parse_line_style("double") == 3
    assert t.parse_line_style("none") == 0x7FFF
    try:
        t.parse_line_style("wavy")
        assert False
    except ValueError as e:
        assert "line_style" in str(e)


def test_build_line_uses_mm_and_color():
    line = t.build_line(0.5, 0xFF0000, "solid", factory)
    assert line.uno_type == "com.sun.star.table.BorderLine2"
    assert line.LineWidth == 50
    assert line.OuterLineWidth == 50
    assert line.Color == 0xFF0000
    assert line.LineStyle == 0
    none = t.build_line(1, 0, "none", factory)
    assert none.LineWidth == 0 and none.LineStyle == 0x7FFF


def test_build_border_marks_only_selected_sides():
    line = t.build_line(0.5, 0, "solid", factory)
    border = t.build_border(["top", "horizontal"], line, factory)
    assert border.uno_type == "com.sun.star.table.TableBorder2"
    assert border.IsTopLineValid is True
    assert border.IsHorizontalLineValid is True
    assert not hasattr(border, "IsBottomLineValid")


def test_padding_values():
    assert t.padding_values(2.0, None) == {
        "TopBorderDistance": 200, "BottomBorderDistance": 200,
        "LeftBorderDistance": 200, "RightBorderDistance": 200}
    assert t.padding_values(None, {"top": 1.5, "right": 0.2}) == {
        "TopBorderDistance": 150, "RightBorderDistance": 20}
    assert t.padding_values(None, None) == {}


def test_padding_values_refuse_bad_types_and_unknown_keys():
    for padding in ("top", ["top"], True):
        try:
            t.padding_values(None, padding)
            assert False
        except ValueError as e:
            assert "padding must be an object" in str(e)
    try:
        t.padding_values(None, {"topp": 5})
        assert False
    except ValueError as e:
        assert "unknown field" in str(e)
    for value in (True, "2", float("nan"), float("inf"), -1):
        try:
            t.padding_values(value, None)
            assert False
        except (ValueError, TypeError, OverflowError):
            pass


def test_tool_metadata_and_mutation():
    tool = t.TableBorder()
    assert tool.name == "table_border"
    assert tool.aliases == ["table_borders"]
    assert tool.doc_types == ["writer"]
    assert tool.detects_mutation(action="apply") is True
    assert tool.detects_mutation(action="get") is False
    ok, error = tool.validate(table_name="Table1", padding_mm=2.0)
    assert ok is True and error is None
    ok, error = tool.validate(table_name="Table1", line_style="wavy")
    assert ok is False and "Allowed" in error


def test_legacy_line_and_line_info():
    line = t.build_legacy_line(0.5, 0xFF0000, factory)
    assert line.uno_type == "com.sun.star.table.BorderLine"
    assert line.OuterLineWidth == 50
    info = t._line_info(line)
    assert info == {"color": 0xFF0000, "width_mm": 0.5,
                    "line_style": "solid"}
    assert t._line_info(None) is None


def test_read_cell_uses_cell_border_properties():
    class Info:
        def hasPropertyByName(self, name):
            return name in ("TopBorder", "TopBorderDistance")

    class Cell:
        def __init__(self):
            self.line = t.build_legacy_line(0.5, 0x0000FF, factory)

        def getPropertySetInfo(self):
            return Info()

        def getPropertyValue(self, name):
            if name == "TopBorder":
                return self.line
            if name == "TopBorderDistance":
                return 199
            raise KeyError(name)

    state = t._read_cell(Cell())
    assert state["border"]["top"] == {
        "color": 0x0000FF, "width_mm": 0.5, "line_style": "solid"}
    assert state["border"]["bottom"] is None
    assert state["padding"]["top"] == 2.0
