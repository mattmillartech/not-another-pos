import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop + "  \u00b7  " + v.clerk }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 96
        spacing: 16
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Sale " + (v.saved.receipt || "") + " done" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; text: "Total " + (v.saved.total || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 64; font.bold: true; text: "Change " + (v.saved.change || "") }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: Math.min((v.saved.lines ? v.saved.lines.length : 0), 6) * 28 + 20
            visible: !!(v.saved.lines && v.saved.lines.length > 0)
            radius: 8
            color: "white"
            border.color: "#c3cad1"
            Column {
                x: 16; y: 10; width: 688; spacing: 4
                Repeater {
                    model: v.saved.lines ? v.saved.lines.slice(0, 6) : []
                    Label { width: 688; elide: Text.ElideRight; font.pixelSize: 16; color: "#16202a"; text: modelData }
                }
            }
        }
        Btn { anchors.horizontalCenter: parent.horizontalCenter; width: 400; height: 96; primary: true; size: 28; text: "New sale"; onTapped: app.newSale() }
    }
}
