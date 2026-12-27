import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop + "  \u00b7  " + v.clerk }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 170
        spacing: 20
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Sale " + (v.saved.receipt || "") + " done" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; text: "Total " + (v.saved.total || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 72; font.bold: true; text: "Change " + (v.saved.change || "") }
        Btn { anchors.horizontalCenter: parent.horizontalCenter; width: 400; height: 96; primary: true; size: 28; text: "New sale"; enabled: !v.saving; onTapped: app.newSale() }
    }
}
