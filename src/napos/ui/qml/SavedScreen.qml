import QtQuick

Item {
    property var s: app.savedView
    Header { title: app.shop + "  \u00b7  " + app.clerk }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 170
        spacing: 20
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Sale " + (s.receipt || "") + " done" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; text: "Total " + (s.total || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 72; font.bold: true; text: "Change " + (s.change || "") }
        Btn { anchors.horizontalCenter: parent.horizontalCenter; width: 400; height: 96; primary: true; size: 28; text: "New sale"; onTapped: app.newSale() }
    }
}
