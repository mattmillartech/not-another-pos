pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: overlay
    property string text: "Working..."

    anchors.fill: parent
    color: Theme.scrimBusy

    MouseArea { anchors.fill: parent }

    Rectangle {
        anchors.centerIn: parent
        width: 420
        height: 120
        radius: Theme.radiusLg
        color: Theme.surface
        border.color: Theme.selected
        border.width: 2

        Label {
            anchors.centerIn: parent
            font.pixelSize: Theme.fontTitle
            font.bold: true
            text: overlay.text || "Working..."
        }
    }
}
