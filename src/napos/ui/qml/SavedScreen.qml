import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    Header { app: screen.app; title: screen.v.shop + "  \u00b7  " + screen.v.clerk }
    Message { app: screen.app; x: 32; y: 736; width: 960; horizontalAlignment: Text.AlignHCenter; maximumLineCount: 1 }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 72
        // In the demo the devices only pretend, and the screen has to say so.
        Label { visible: !!screen.v.saved.simulated; anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 16; color: "#4a545e"; text: screen.v.saved.simulated || "" }
        spacing: 12
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Sale " + (screen.v.saved.receipt || "") + " done" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; text: "Total " + (screen.v.saved.total || "") }
        Label { visible: !!screen.v.saved.invoice; width: 960; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 22; font.bold: true; text: screen.v.saved.invoice || "" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 60; font.bold: true; text: "Change " + (screen.v.saved.change || "") }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: deviceAlerts.height + 20
            visible: !!(screen.v.saved.printerAlert || screen.v.saved.drawerAlert || screen.v.saved.reprintStatus)
            radius: 8
            color: (screen.v.saved.printerAlert || screen.v.saved.drawerAlert) ? "#fff8eb" : "#edf7ed"
            border.color: (screen.v.saved.printerAlert || screen.v.saved.drawerAlert) ? "#d9822b" : "#2e7d32"
            Column {
                id: deviceAlerts
                x: 16; y: 10; width: 688; spacing: 4
                Label {
                    visible: !!screen.v.saved.printerAlert
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: 17
                    font.bold: true
                    color: "#8a4b08"
                    text: screen.v.saved.printerAlert || ""
                }
                Label {
                    visible: !!screen.v.saved.drawerAlert
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: 17
                    font.bold: true
                    color: "#8a4b08"
                    text: screen.v.saved.drawerAlert || ""
                }
                Label {
                    visible: !!screen.v.saved.reprintStatus
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: 17
                    font.bold: true
                    color: "#1f5c24"
                    text: screen.v.saved.reprintStatus || ""
                }
            }
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: saleLines.height + 20
            visible: !!(screen.v.saved.lines && screen.v.saved.lines.length > 0)
            radius: 8
            color: "white"
            border.color: "#c3cad1"
            Column {
                id: saleLines
                x: 16; y: 10; width: 688; spacing: 4
                Repeater {
                    model: screen.v.saved.lines || []
                    Label { required property var modelData; width: 688; elide: Text.ElideRight; font.pixelSize: 16; color: "#16202a"; text: modelData }
                }
                Label { visible: !!screen.v.saved.more; width: 688; font.pixelSize: 16; font.bold: true; text: screen.v.saved.more || "" }
            }
        }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 16
            Btn {
                visible: !!screen.v.saved.canReprint
                width: 240
                height: 80
                size: 22
                text: screen.v.saved.printing ? "Printing" : "Reprint receipt"
                enabled: !screen.v.saved.printing
                onTapped: screen.app.reprintReceipt()
            }
            Btn {
                width: 320
                height: 80
                primary: true
                size: 26
                text: "New sale"
                onTapped: screen.app.newSale()
            }
        }
    }
}
