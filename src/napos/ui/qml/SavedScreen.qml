import QtQuick

Item {
    property var s: app.savedView
    Header { title: app.shop + "  \u00b7  " + app.clerk }
    Message { x: 32; y: 736; width: 960; horizontalAlignment: Text.AlignHCenter; maximumLineCount: 1 }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 72
        // In the demo the devices only pretend, and the screen has to say so.
        Label { visible: !!s.simulated; anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 16; color: "#4a545e"; text: s.simulated || "" }
        spacing: 12
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Sale " + (s.receipt || "") + " done" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; text: "Total " + (s.total || "") }
        Label { visible: !!s.invoice; width: 960; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 22; font.bold: true; text: s.invoice || "" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 60; font.bold: true; text: "Change " + (s.change || "") }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: deviceAlerts.height + 20
            visible: !!(s.printerAlert || s.drawerAlert || s.reprintStatus)
            radius: 8
            color: (s.printerAlert || s.drawerAlert) ? "#fff8eb" : "#edf7ed"
            border.color: (s.printerAlert || s.drawerAlert) ? "#d9822b" : "#2e7d32"
            Column {
                id: deviceAlerts
                x: 16; y: 10; width: 688; spacing: 4
                Label {
                    visible: !!s.printerAlert
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: 17
                    font.bold: true
                    color: "#8a4b08"
                    text: s.printerAlert || ""
                }
                Label {
                    visible: !!s.drawerAlert
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: 17
                    font.bold: true
                    color: "#8a4b08"
                    text: s.drawerAlert || ""
                }
                Label {
                    visible: !!s.reprintStatus
                    width: 688
                    wrapMode: Text.WordWrap
                    font.pixelSize: 17
                    font.bold: true
                    color: "#1f5c24"
                    text: s.reprintStatus || ""
                }
            }
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: saleLines.height + 20
            visible: !!(s.lines && s.lines.length > 0)
            radius: 8
            color: "white"
            border.color: "#c3cad1"
            Column {
                id: saleLines
                x: 16; y: 10; width: 688; spacing: 4
                Repeater {
                    model: s.lines || []
                    Label { width: 688; elide: Text.ElideRight; font.pixelSize: 16; color: "#16202a"; text: modelData }
                }
                Label { visible: !!s.more; width: 688; font.pixelSize: 16; font.bold: true; text: s.more || "" }
            }
        }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 16
            Btn {
                visible: !!s.canReprint
                width: 240
                height: 80
                size: 22
                text: s.printing ? "Printing" : "Reprint receipt"
                enabled: !s.printing
                onTapped: app.reprintReceipt()
            }
            Btn {
                width: 320
                height: 80
                primary: true
                size: 26
                text: "New sale"
                onTapped: app.newSale()
            }
        }
    }
}
