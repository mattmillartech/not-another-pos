pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls as Controls

Rectangle {
    id: overlay
    property string text: "Working..."

    anchors.fill: parent
    color: Theme.scrimBusy

    MouseArea { anchors.fill: parent }

    Rectangle {
        id: card
        objectName: "busyOverlayCard"
        anchors.centerIn: parent
        width: 420
        height: Math.max(120, contentColumn.implicitHeight + 48)
        radius: Theme.radiusLg
        color: Theme.surface
        border.color: Theme.selected
        border.width: 2

        Column {
            id: contentColumn
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.verticalCenter: parent.verticalCenter
            anchors.leftMargin: 24
            anchors.rightMargin: 24
            spacing: 14

            Controls.BusyIndicator {
                id: busyIndicator
                objectName: "busyOverlayIndicator"
                anchors.horizontalCenter: parent.horizontalCenter
                width: 32
                height: 32
                running: overlay.visible
            }

            Label {
                id: statusLabel
                objectName: "busyOverlayLabel"
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: Theme.fontTitle
                font.bold: true
                wrapMode: Text.Wrap
                maximumLineCount: 3
                elide: Text.ElideRight
                text: overlay.text || "Working..."
            }
        }
    }
}
