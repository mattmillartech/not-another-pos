pragma ComponentBehavior: Bound
import QtQuick

// Modal overlay that blocks taps while off-UI-thread work runs.
Rectangle {
    id: overlay
    property bool active: false
    property string text: ""
    anchors.fill: parent
    visible: overlay.active
    color: "#66000000"
    MouseArea { anchors.fill: parent }
    Rectangle {
        anchors.centerIn: parent
        width: 420
        height: 120
        radius: 12
        color: "#ffffff"
        border.color: "#1f3b57"
        border.width: 2
        Label {
            anchors.centerIn: parent
            font.pixelSize: 22
            font.bold: true
            text: overlay.text || "Working..."
        }
    }
}
