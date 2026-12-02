# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Readable style properties for style_set (#2647)."""

import pytest

from plugin.modules.writer import style_props as sp


def as_dict(changes):
    return {name: (prop, value) for name, prop, value in changes}


def test_translates_units_and_enums():
    got = as_dict(sp.translate(sp.PARA, {
        "font_name": " Liberation Serif ", "font_size": 13, "bold": True,
        "italic": False, "color": "#1a2B3c", "space_before": 4.25,
        "line_spacing": 115, "align": "Justify"}))
    assert got["font_name"] == ("CharFontName", "Liberation Serif")
    assert got["font_size"] == ("CharHeight", 13.0)
    assert got["bold"] == ("CharWeight", 150.0)
    assert got["italic"] == ("CharPosture",
                             ("enum", "com.sun.star.awt.FontSlant", "NONE"))
    assert got["color"] == ("CharColor", 0x1A2B3C)
    assert got["space_before"] == ("ParaTopMargin", 425)
    assert got["line_spacing"][1][2] == {"Mode": 0, "Height": 115}
    assert got["align"] == ("ParaAdjust", ("enum",
                            "com.sun.star.style.ParagraphAdjust", "BLOCK"))


def test_properties_are_scoped_to_their_family():
    with pytest.raises(sp.StyleValueError, match="not settable on "
                       "CharacterStyles: align"):
        sp.translate(sp.CHAR, {"align": "left"})
    with pytest.raises(sp.StyleValueError, match="Allowed: margin_bottom"):
        sp.translate(sp.PAGE, {"font_name": "X"})


@pytest.mark.parametrize("props, message", [
    ({"font_size": "12"}, "font_size must be a number"),
    ({"font_size": 0}, "between 1 and 1000"),
    ({"bold": "yes"}, "bold must be true or false"),
    ({"color": "red"}, "colour like #1A2B3C"),
    ({"align": "middle"}, "align must be one of"),
    ({"CharHeight": 12}, "not settable"),
    ({}, "non-empty object"),
])
def test_rejects_bad_values_with_a_reason(props, message):
    with pytest.raises(sp.StyleValueError, match=message):
        sp.translate(sp.PARA, props)


def test_unknown_family_is_refused():
    with pytest.raises(sp.StyleValueError, match="family must be one of"):
        sp.translate("FrameStyles", {"font_name": "X"})


class Enum:
    def __init__(self, value):
        self.value = value


class Spacing:
    Mode, Height = 0, 115


@pytest.mark.parametrize("name, raw, readable", [
    ("font_size", 12.0, 12.0),
    ("bold", 150.0, True),
    ("bold", 100.0, False),
    ("italic", Enum("ITALIC"), True),
    ("color", 0x00FF00, "#00FF00"),
    ("color", -1, "auto"),
    ("space_after", 425, 4.25),
    ("line_spacing", Spacing(), 115),
    ("align", 2, "justify"),            # Writer reads ParaAdjust as a short
    ("align", Enum("CENTER"), "center"),
    ("orientation", True, "landscape"),
    ("indent_before_text", 751, 7.51),
    ("indent_first_line", -751, -7.51),
    ("same_style_no_space", True, True),
    ("activate_page", False, False),
    ("cell_background", 0x12AB34, "#12AB34"),
])
def test_reads_back_in_readable_form(name, raw, readable):
    assert sp.read_back(name, raw) == readable


def test_translates_new_paragraph_style_properties():
    got = as_dict(sp.translate(sp.PARA, {
        "indent_before_text": 7.51, "indent_first_line": -7.51,
        "same_style_no_space": True, "activate_page": False}))
    assert got["indent_before_text"] == ("ParaLeftMargin", 751)
    assert got["indent_first_line"] == ("ParaFirstLineIndent", -751)
    assert got["same_style_no_space"] == ("ParaContextMargin", True)
    assert got["activate_page"] == ("ParaRegisterModeActive", False)


def test_cell_style_border_padding_and_background_are_flattened():
    changes = sp.translate(sp.CELL, {
        "border": {"top": {"width_mm": 0.5, "color": "#ff0000",
                           "line_style": "dashed"}},
        "padding": {"top": 2, "left": 3},
        "cell_background": "#12AB34"})
    assert [(name, prop) for name, prop, _ in changes] == [
        ("border", "TopBorder"),
        ("cell_background", "BackColor"),
        ("padding", "TopBorderDistance"),
        ("padding", "LeftBorderDistance")]
    values = {prop: value for _, prop, value in changes}
    assert values["BackColor"] == 0x12AB34
    assert values["TopBorderDistance"] == 200
    assert values["LeftBorderDistance"] == 300
    line = values["TopBorder"]
    assert line[0] == "struct"
    assert line[1] == "com.sun.star.table.BorderLine2"
    assert line[2] == {"Color": 0xFF0000, "InnerLineWidth": 0,
                       "OuterLineWidth": 50, "LineDistance": 0,
                       "LineStyle": 2, "LineWidth": 50}


def test_border_none_and_bad_cell_values():
    changes = sp.translate(sp.CELL, {
        "border": {"bottom": {"width_mm": 0}}})
    assert changes[0][2][2]["LineStyle"] == 0x7FFF
    for props in (
            {"border": {"top": {"line_style": "wavy"}}},
            {"border": {"middle": {"width_mm": 1}}},
            {"border": "top"},
            {"padding": {"top": -1}},
            {"padding": {}},
            {"cell_background": "red"}):
        with pytest.raises(sp.StyleValueError):
            sp.translate(sp.CELL, props)


def test_new_properties_are_scoped_to_their_family():
    with pytest.raises(sp.StyleValueError, match="not settable"):
        sp.translate(sp.PARA, {"border": {}})
    with pytest.raises(sp.StyleValueError, match="not settable"):
        sp.translate(sp.CELL, {"indent_before_text": 1})
    assert "border" in sp.allowed_for(sp.CELL)
    assert "indent_first_line" in sp.allowed_for(sp.PARA)


class BorderLine:
    LineWidth = 50
    Color = 0xFF0000
    LineStyle = 2


def test_reads_back_grouped_border_and_padding():
    assert sp.read_back("border", {"TopBorder": BorderLine()})["top"] == {
        "width_mm": 0.5, "color": "#FF0000", "line_style": "dashed"}
    assert sp.read_back("padding", {"TopBorderDistance": 200}) == {
        "top": 2.0}
