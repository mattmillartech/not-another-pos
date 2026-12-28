import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var d: v.devices
    Header { app: componentRoot.app; title: "ADMIN  \u00b7  Devices"; admin: true; adminNav: true }
    AdminNavBar { app: componentRoot.app; active: "settings" }
    SettingsNav { app: componentRoot.app; active: "devices" }
    Column {
        x: 192
        y: 120
        spacing: 8
        Label { text: "Receipt printer (tap to change)" }
        Btn { width: 404; height: 64; text: d.printer || ""; onTapped: componentRoot.app.nextPrinter() }
        Row {
            spacing: 8
            Btn { width: 198; height: 56; size: 16; text: "Paper: " + (d.paper || ""); onTapped: componentRoot.app.togglePaper() }
            Btn { width: 198; height: 56; size: 16; text: "Print a test slip"; enabled: !!d.hasPrinter; onTapped: componentRoot.app.testPrinter() }
        }
        Item { width: 1; height: 12 }
        Label { text: "Cash drawer" }
        Btn {
            width: 404; height: 56
            enabled: !!d.hasPrinter
            selected: !!d.drawer
            text: d.drawer ? "Plugged into the printer: yes" : "Plugged into the printer: no"
            onTapped: componentRoot.app.toggleDrawerPluggedIn()
        }
        Label { width: 404; wrapMode: Text.WordWrap; text: "To try it, use No sale under Drawer, which records why it was opened." }
        Item { width: 1; height: 12 }
        Label { text: "Barcode scanner" }
        Label { width: 404; wrapMode: Text.WordWrap; text: "A USB scanner types like a keyboard, so it needs no setting here." }
    }
    Column {
        x: 612
        y: 120
        spacing: 8
        Label { text: "Scale port (tap to change)" }
        Btn { width: 404; height: 64; text: d.port || ""; onTapped: componentRoot.app.nextScalePort() }
        Btn { width: 404; height: 56; text: "Scale speed: " + (d.speed || ""); onTapped: componentRoot.app.nextScaleSpeed() }
        Label { width: 404; height: 64; font.pixelSize: 32; fontSizeMode: Text.Fit; minimumPixelSize: 14; wrapMode: Text.WordWrap; text: componentRoot.app.scaleLine }
        Item { width: 1; height: 12 }
        Label { text: "Items sold by weight" }
        Btn { width: 404; height: 56; size: 17; text: "New weighed items are priced per " + (d.unit || ""); onTapped: componentRoot.app.toggleWeightUnit() }
        Label { width: 404; wrapMode: Text.WordWrap; text: "The scale has to weigh in the unit an item is priced in." }
    }
    Label { x: 192; y: 720; width: 824; wrapMode: Text.WordWrap; color: v.messageGood ? "#14633f" : "#a3261b"; font.bold: true; text: v.message }
}
