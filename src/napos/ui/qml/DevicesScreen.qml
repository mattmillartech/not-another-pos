pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: componentRoot
    required property Controller app
    property var st: componentRoot.app.status
    property var d: componentRoot.app.devices.view
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: componentRoot.app
        admin: true
        section: true
        title: "Devices"
        backText: "Settings"
        onBack: componentRoot.app.go("settings")
    }
    Column {
        x: 16
        y: 72
        spacing: 8
        Label { text: "Receipt printer (tap to change)" }
        Btn { width: 480; height: 64; enabled: !!componentRoot.d.scanned && !componentRoot.d.scanning; text: componentRoot.d.printer || ""; onTapped: componentRoot.app.devices.nextPrinter() }
        Btn { width: 480; height: 56; text: "Network printer (TCP/9100)"; onTapped: componentRoot.app.devices.editNetworkPrinter() }
        Row {
            spacing: 8
            Btn { width: 236; height: 56; size: 16; text: "Paper: " + (componentRoot.d.paper || ""); onTapped: componentRoot.app.devices.togglePaper() }
            Btn {
                width: 236; height: 56
                text: componentRoot.d.printing ? "Printing..." : "Print a test slip"
                enabled: !!componentRoot.d.hasPrinter && !componentRoot.d.printing
                reason: componentRoot.d.hasPrinter ? "" : "Choose a receipt printer first"
                onTapped: componentRoot.app.devices.testPrinter()
            }
        }
        Label {
            objectName: "printerReadinessLabel"
            width: 480
            wrapMode: Text.WordWrap
            color: componentRoot.d.printerStatusBad ? Theme.danger : (componentRoot.d.printerStatusGood ? Theme.primary : Theme.textMuted)
            font.bold: !!componentRoot.d.printerStatusBad || !!componentRoot.d.printerStatusGood
            text: componentRoot.d.printerStatus || ""
        }
        Item { width: 1; height: 16 }
        Label { text: "Cash drawer" }
        Btn {
            width: 480; height: 56
            enabled: !!componentRoot.d.hasPrinter
            reason: componentRoot.d.hasPrinter ? "" : "Choose a receipt printer first"
            selected: !!componentRoot.d.drawer
            text: componentRoot.d.drawer ? "Plugged into the printer: yes" : "Plugged into the printer: no"
            onTapped: componentRoot.app.devices.toggleDrawerPluggedIn()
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
        Btn { width: 480; height: 64; enabled: !!componentRoot.d.scanned && !componentRoot.d.scanning; text: componentRoot.d.port || ""; onTapped: componentRoot.app.devices.nextScalePort() }
        Btn { width: 480; height: 56; text: "Scale speed: " + (componentRoot.d.speed || ""); onTapped: componentRoot.app.devices.nextScaleSpeed() }
        Label { width: 480; height: 64; font.pixelSize: Theme.fontH1; fontSizeMode: Text.Fit; minimumPixelSize: 14; wrapMode: Text.WordWrap; text: componentRoot.app.scaleLine }
        Item { width: 1; height: 16 }
        Label { text: "Items sold by weight" }
        Btn { width: 480; height: 56; text: "New weighed items are priced per " + (componentRoot.d.unit || ""); onTapped: componentRoot.app.devices.toggleWeightUnit() }
        Label { width: 480; wrapMode: Text.WordWrap; text: "Scale readings convert automatically to each item's pricing unit." }
    }
    Btn {
        x: 772
        y: 648
        width: 236
        height: 56
        enabled: !componentRoot.d.scanning
        text: componentRoot.d.scanning ? "Scanning..." : "Rescan"
        onTapped: componentRoot.app.devices.rescanDevices()
    }
    Label { x: 16; y: 720; width: 990; wrapMode: Text.WordWrap; color: componentRoot.st.messageGood ? Theme.primary : Theme.danger; font.bold: true; text: componentRoot.st.message }
}
