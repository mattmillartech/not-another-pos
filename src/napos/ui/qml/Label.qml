pragma ComponentBehavior: Bound
import QtQuick

Text {
    textFormat: Text.PlainText  // names come from files; markup in one must never be read
    font.pixelSize: Theme.fontBody
    color: Theme.textPrimary
    elide: Text.ElideRight
}
