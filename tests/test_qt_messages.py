from __future__ import annotations

from PySide6.QtCore import qWarning


def test_qt_messages_ignores_offscreen_font_directory_warning(qt_messages: list[str]) -> None:
    qWarning(
        "QFontDatabase: Cannot find font directory C:/Users/runneradmin/AppData/Local/Temp/fonts. "
        "Note that Qt no longer ships fonts."
    )
    qWarning("QFontDatabase: Cannot find font directory")

    assert not qt_messages


def test_qt_messages_records_qml_and_other_qt_warnings(qt_messages: list[str]) -> None:
    qml_warning = "qrc:/napos/Main.qml:42: ReferenceError: missingProp is not defined"
    other_font_error = "QFontDatabase: Failed to load bundled font Inter-Regular.ttf"
    other_qt_warning = "QQuickItem: unexpected layout cycle"

    qWarning(qml_warning)
    qWarning(other_font_error)
    qWarning(other_qt_warning)

    assert qt_messages == [qml_warning, other_font_error, other_qt_warning]


def test_qt_messages_ignores_font_directory_warning_while_keeping_real_warnings(qt_messages: list[str]) -> None:
    real_warning = "file:///app/Main.qml:12: TypeError: Cannot read property 'text' of null"

    qWarning("QFontDatabase: Cannot find font directory /nonexistent/fonts")
    qWarning(real_warning)

    assert qt_messages == [real_warning]


def test_qt_messages_requires_exact_prefix_for_font_directory_filter(qt_messages: list[str]) -> None:
    wrapped_warning = "Unexpected prefix: QFontDatabase: Cannot find font directory /nonexistent/fonts"

    qWarning(wrapped_warning)

    assert qt_messages == [wrapped_warning]
