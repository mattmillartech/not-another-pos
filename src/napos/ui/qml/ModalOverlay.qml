pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: overlay
    property real dialogWidth: 520
    property real dialogHeight: 240
    property real dialogVerticalOffset: 0
    default property alias content: card.data

    anchors.fill: parent
    color: Theme.scrimModal

    MouseArea { anchors.fill: parent }

    Rectangle {
        id: card
        anchors.centerIn: parent
        anchors.verticalCenterOffset: overlay.dialogVerticalOffset
        width: overlay.dialogWidth
        height: overlay.dialogHeight
        radius: Theme.radiusLg
        color: Theme.surface
    }
}
