import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var d: v.devices
    Header { app: componentRoot.app; title: "ADMIN  \u00b7  Devices"; admin: true; bannerRight: 736 }
    Btn { x: 744; y: 4; width: 96; height: 48; text: "Settings"; onTapped: componentRoot.app.go("settings") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: componentRoot.app.go("sell") }
    Column {
        x: 16
        y: 72
        spacing: 8
        Label { text: "Receipt printer (tap to change)" }
        Btn { width: 480; height: 64; text: d.printer || ""; onTapped: componentRoot.app.nextPrinter() }
        Row {
            spacing: 8
            Btn { width: 236; height: 56; size: 16; text: "Paper: " + (d.paper || ""); onTapped: componentRoot.app.togglePaper() }
            Btn {
                width: 236; height: 56
                text: d.printing ? "Printing..." : "Print a test slip"
                enabled: !!d.hasPrinter && !d.printing
                reason: d.hasPrinter ? "" : "Choose a receipt printer first"
                onTapped: componentRoot.app.testPrinter()
            }
        }
        Item { width: 1; height: 16 }
        Label { text: "Cash drawer" }
        Btn {
            width: 480; height: 56
            enabled: !!d.hasPrinter
            reason: d.hasPrinter ? "" : "Choose a receipt printer first"
            selected: !!d.drawer
            text: d.drawer ? "Plugged into the printer: yes" : "Plugged into the printer: no"
            onTapped: componentRoot.app.toggleDrawerPluggedIn()
        }
        Label { width: 480; wrapMode: Text.WordWrap; text: "To try it, use No sale under Drawer, which records why it was opened." }
        Item { width: 1; height: 16 }
        Label { text: "Barcode scanner" }
        Label { width: 480; wrapMode: Text.WordWrap; text: "A USB scanner types like a keyboard, so it needs no setting here." }
    }
    Column {
        x: 528
        y: 72
        spacing: 8
        Label { text: "Scale port (tap to change)" }
        Btn { width: 480; height: 64; text: d.port || ""; onTapped: componentRoot.app.nextScalePort() }
        Btn { width: 480; height: 56; text: "Scale speed: " + (d.speed || ""); onTapped: componentRoot.app.nextScaleSpeed() }
        Label { width: 480; height: 64; font.pixelSize: Theme.fontH1; fontSizeMode: Text.Fit; minimumPixelSize: 14; wrapMode: Text.WordWrap; text: componentRoot.app.scaleLine }
        Item { width: 1; height: 16 }
        Label { text: "Items sold by weight" }
        Btn { width: 480; height: 56; text: "New weighed items are priced per " + (d.unit || ""); onTapped: componentRoot.app.toggleWeightUnit() }
        Label { width: 480; wrapMode: Text.WordWrap; text: "The scale has to weigh in the unit an item is priced in." }
    }
    Btn {
        x: 772
        y: 648
        width: 236
        height: 56
        enabled: !d.scanning
        text: d.scanning ? "Scanning..." : "Rescan"
        onTapped: componentRoot.app.rescanDevices()
    }
    Label { x: 16; y: 720; width: 990; wrapMode: Text.WordWrap; color: v.messageGood ? Theme.primary : Theme.danger; font.bold: true; text: v.message }
}
