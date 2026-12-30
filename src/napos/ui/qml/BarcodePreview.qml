pragma ComponentBehavior: Bound
import QtQuick

// Centered Code 128B barcode preview with human-readable code underneath.
Item {
    id: root
    property string code: ""
    property var bars: []
    property int totalModules: 0
    property int barHeight: 40

    readonly property real maxBarWidth: Math.max(0, width - 24)
    readonly property real moduleWidth: totalModules > 0 ? Math.min(2.0, maxBarWidth / totalModules) : 0
    readonly property real graphicWidth: Math.round(totalModules * moduleWidth)

    visible: root.code !== "" && root.totalModules > 0
    implicitHeight: visible ? (root.barHeight + 24) : 0

    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        spacing: 4

        Item {
            anchors.horizontalCenter: parent.horizontalCenter
            width: root.graphicWidth
            height: root.barHeight

            Repeater {
                model: root.bars
                Rectangle {
                    required property var modelData
                    x: modelData.x * root.moduleWidth
                    y: 0
                    width: Math.max(1, modelData.w * root.moduleWidth)
                    height: root.barHeight
                    color: Theme.textPrimary
                }
            }
        }

        Text {
            objectName: "receiptBarcodeLabel"
            anchors.horizontalCenter: parent.horizontalCenter
            font.family: Theme.receiptFamily
            font.pixelSize: Theme.fontXs
            color: Theme.textPrimary
            textFormat: Text.PlainText
            text: root.code
        }
    }
}
