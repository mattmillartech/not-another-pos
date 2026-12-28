import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property bool showingQr: !!(v.saved && v.saved.showQr)
    property string printLabel: v.saved.printing ? "Printing" : (v.saved.printed || v.saved.printerAlert) ? "Reprint" : "Print"

    Header { app: componentRoot.app; title: v.shop + "  \u00b7  " + v.clerk }
    Message { app: componentRoot.app; x: 32; y: 736; width: 960; horizontalAlignment: Text.AlignHCenter; maximumLineCount: 1 }

    // ----- Standard post-sale summary view -----
    Column {
        visible: !componentRoot.showingQr
        anchors.horizontalCenter: parent.horizontalCenter
        y: 68
        spacing: 10
        // In the demo the devices only pretend, and the screen has to say so.
        Label { visible: !!v.saved.simulated; anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 16; color: "#4a545e"; text: v.saved.simulated || "" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Sale " + (v.saved.receipt || "") + " done" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; text: "Total " + (v.saved.total || "") }
        Label { visible: !!v.saved.invoice; width: 960; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 22; font.bold: true; text: v.saved.invoice || "" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 56; font.bold: true; text: "Change " + (v.saved.change || "") }
        Label {
            visible: !!v.saved.noReceiptDefault && !v.saved.printed && !v.saved.printerAlert
            anchors.horizontalCenter: parent.horizontalCenter
            font.pixelSize: 18
            color: "#4a545e"
            text: "No receipt printed (shop default). Choose Print or QR receipt if needed."
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 760
            height: deviceAlerts.height + 20
            visible: !!(v.saved.printerAlert || v.saved.drawerAlert || v.saved.reprintStatus)
            radius: 8
            color: (v.saved.printerAlert || v.saved.drawerAlert) ? "#fff8eb" : "#edf7ed"
            border.color: (v.saved.printerAlert || v.saved.drawerAlert) ? "#d9822b" : "#2e7d32"
            Column {
                id: deviceAlerts
                x: 16; y: 10; width: 728; spacing: 4
                Label {
                    visible: !!v.saved.printerAlert
                    width: 728
                    wrapMode: Text.WordWrap
                    font.pixelSize: 18
                    font.bold: true
                    color: "#8a4b08"
                    text: v.saved.printerAlert || ""
                }
                Label {
                    visible: !!v.saved.drawerAlert
                    width: 728
                    wrapMode: Text.WordWrap
                    font.pixelSize: 18
                    font.bold: true
                    color: "#8a4b08"
                    text: v.saved.drawerAlert || ""
                }
                Label {
                    visible: !!v.saved.reprintStatus
                    width: 728
                    wrapMode: Text.WordWrap
                    font.pixelSize: 18
                    font.bold: true
                    color: "#1f5c24"
                    text: v.saved.reprintStatus || ""
                }
            }
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 760
            height: saleLines.height + 20
            visible: !!(v.saved.lines && v.saved.lines.length > 0)
            radius: 8
            color: "white"
            border.color: "#c3cad1"
            Column {
                id: saleLines
                x: 16; y: 10; width: 728; spacing: 4
                Repeater {
                    model: v.saved.lines || []
                    Label { width: 728; elide: Text.ElideRight; font.pixelSize: 16; color: "#16202a"; text: modelData }
                }
                Label { visible: !!v.saved.more; width: 728; font.pixelSize: 16; font.bold: true; text: v.saved.more || "" }
            }
        }
    }

    // ----- Offline QR receipt view -----
    Item {
        visible: componentRoot.showingQr
        x: 0; y: 56; width: 1024; height: 580

        Column {
            x: 36; y: 20; width: 456; spacing: 12
            Label {
                visible: !!v.saved.simulated
                width: 456
                wrapMode: Text.WordWrap
                font.pixelSize: 16
                color: "#4a545e"
                text: v.saved.simulated || ""
            }
            Label {
                width: 456
                font.pixelSize: 40
                font.bold: true
                text: "Receipt #" + (v.saved.receipt || "")
            }
            Label {
                width: 456
                font.pixelSize: 28
                text: "Total " + (v.saved.total || "")
            }
            Label {
                visible: !!v.saved.invoice
                width: 456
                wrapMode: Text.WordWrap
                font.pixelSize: 20
                font.bold: true
                text: v.saved.invoice || ""
            }
            Label {
                width: 456
                font.pixelSize: 52
                font.bold: true
                text: "Change " + (v.saved.change || "")
            }
            Label {
                width: 456
                wrapMode: Text.WordWrap
                font.pixelSize: 18
                color: "#4a545e"
                text: "Ask the customer to scan this QR code with their phone camera. Works offline."
            }
            Label {
                visible: !!v.saved.qrTruncated
                width: 456
                wrapMode: Text.WordWrap
                font.pixelSize: 18
                color: "#4a545e"
                text: "Long basket summarized in QR code. The full sale is saved under this receipt number."
            }
            Rectangle {
                width: 456
                height: qrAlerts.height + 16
                visible: !!(v.saved.printerAlert || v.saved.drawerAlert || v.saved.reprintStatus)
                radius: 8
                color: (v.saved.printerAlert || v.saved.drawerAlert) ? "#fff8eb" : "#edf7ed"
                border.color: (v.saved.printerAlert || v.saved.drawerAlert) ? "#d9822b" : "#2e7d32"
                Column {
                    id: qrAlerts
                    x: 12; y: 8; width: 432; spacing: 4
                    Label {
                        visible: !!v.saved.printerAlert
                        width: 432
                        wrapMode: Text.WordWrap
                        font.pixelSize: 18
                        font.bold: true
                        color: "#8a4b08"
                        text: v.saved.printerAlert || ""
                    }
                    Label {
                        visible: !!v.saved.drawerAlert
                        width: 432
                        wrapMode: Text.WordWrap
                        font.pixelSize: 18
                        font.bold: true
                        color: "#8a4b08"
                        text: v.saved.drawerAlert || ""
                    }
                    Label {
                        visible: !!v.saved.reprintStatus
                        width: 432
                        wrapMode: Text.WordWrap
                        font.pixelSize: 18
                        font.bold: true
                        color: "#1f5c24"
                        text: v.saved.reprintStatus || ""
                    }
                }
            }
        }

        Rectangle {
            x: 528; y: 16; width: 460; height: 540
            radius: 12
            color: "#ffffff"
            border.color: "#c3cad1"
            border.width: 2
            Column {
                anchors.centerIn: parent
                spacing: 12
                Image {
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: 400
                    height: 400
                    smooth: false
                    cache: false
                    fillMode: Image.PreserveAspectFit
                    source: v.saved.qrImage || ""
                }
                Label {
                    anchors.horizontalCenter: parent.horizontalCenter
                    font.pixelSize: 18
                    font.bold: true
                    color: "#16202a"
                    text: "Scan for receipt #" + (v.saved.receipt || "")
                }
            }
        }
    }

    // ----- Bottom receipt and next-sale touch controls -----
    Row {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 644
        spacing: 12
        Btn {
            width: 216
            height: 76
            size: 20
            text: componentRoot.printLabel
            enabled: !!v.saved.canReprint && !v.saved.printing
            reason: v.saved.canReprint ? "" : "No printer configured"
            onTapped: componentRoot.app.reprintReceipt()
        }
        Btn {
            width: 216
            height: 76
            size: 20
            selected: componentRoot.showingQr
            text: componentRoot.showingQr ? "Hide QR" : "QR receipt"
            onTapped: componentRoot.showingQr ? componentRoot.app.hideQrReceipt() : componentRoot.app.showQrReceipt()
        }
        Btn {
            width: 216
            height: 76
            size: 20
            text: "No receipt"
            onTapped: componentRoot.app.noReceipt()
        }
        Btn {
            width: 264
            height: 76
            primary: true
            size: 24
            text: "New sale"
            onTapped: componentRoot.app.newSale()
        }
    }
}
