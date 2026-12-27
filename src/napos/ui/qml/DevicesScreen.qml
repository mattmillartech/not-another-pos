import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var d: screen.v.devices
    Header { app: screen.app; title: "ADMIN  \u00b7  Devices"; admin: true; bannerRight: 736 }
    Btn { x: 744; y: 4; width: 96; height: 48; text: "Settings"; onTapped: screen.app.go("settings") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }
    Column {
        x: 16
        y: 72
        spacing: 8
        Label { text: "Receipt printer (tap to change)" }
        Btn { width: 480; height: 64; text: screen.d.printer || ""; onTapped: screen.app.nextPrinter() }
        Row {
            spacing: 8
            Btn { width: 236; height: 56; size: 16; text: "Paper: " + (screen.d.paper || ""); onTapped: screen.app.togglePaper() }
            Btn { width: 236; height: 56; text: "Print a test slip"; enabled: !!screen.d.hasPrinter; onTapped: screen.app.testPrinter() }
        }
        Item { width: 1; height: 16 }
        Label { text: "Cash drawer" }
        Btn {
            width: 480; height: 56
            enabled: !!screen.d.hasPrinter
            selected: !!screen.d.drawer
            text: screen.d.drawer ? "Plugged into the printer: yes" : "Plugged into the printer: no"
            onTapped: screen.app.toggleDrawerPluggedIn()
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
        Btn { width: 480; height: 64; text: screen.d.port || ""; onTapped: screen.app.nextScalePort() }
        Btn { width: 480; height: 56; text: "Scale speed: " + (screen.d.speed || ""); onTapped: screen.app.nextScaleSpeed() }
        Label { width: 480; height: 64; font.pixelSize: 32; fontSizeMode: Text.Fit; minimumPixelSize: 14; wrapMode: Text.WordWrap; text: screen.app.scaleLine }
        Item { width: 1; height: 16 }
        Label { text: "Items sold by weight" }
        Btn { width: 480; height: 56; text: "New weighed items are priced per " + (screen.d.unit || ""); onTapped: screen.app.toggleWeightUnit() }
        Label { width: 480; wrapMode: Text.WordWrap; text: "The scale has to weigh in the unit an item is priced in." }
    }
    Label { x: 16; y: 720; width: 990; wrapMode: Text.WordWrap; color: screen.v.messageGood ? "#14633f" : "#a3261b"; font.bold: true; text: screen.v.message }
}
