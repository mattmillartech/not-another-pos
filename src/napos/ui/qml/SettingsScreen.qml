import QtQuick

// The links to each part of the settings, the switches that have no page of their own, and passcodes.
Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: componentRoot.app
        admin: true
        section: true
        title: "Settings"
        backText: "Admin"
        onBack: componentRoot.app.go("admin_home")
    }
    Btn { x: 8; y: 88; width: 246; height: 64; text: "Sales tax: " + (v.taxSettings.enabled ? "on" : "off"); onTapped: componentRoot.app.go("tax") }
    Btn { x: 262; y: 88; width: 246; height: 64; text: "Staff"; onTapped: componentRoot.app.go("staff") }
    Btn { x: 8; y: 160; width: 246; height: 64; text: "Shop & receipts"; onTapped: componentRoot.app.go("shop") }
    Btn { x: 262; y: 160; width: 246; height: 64; text: "Other payment methods"; onTapped: componentRoot.app.go("methods") }
    Btn { x: 8; y: 232; width: 246; height: 64; visible: !!v.hasHardware; text: "Printer, drawer and scale"; onTapped: componentRoot.app.go("devices") }
    Btn { x: 262; y: 232; width: 246; height: 64; visible: !!v.canBackUp; text: "Backups"; onTapped: componentRoot.app.go("backups") }

    Label { x: 8; y: 312; text: "Weighing (when a scale is connected)" }
    Row {
        x: 8
        y: 336
        spacing: 8
        Btn {
            width: 246; height: 56; size: Theme.fontMd
            selected: !!(v.weighSettings && v.weighSettings.manualWeightAdmin)
            text: (v.weighSettings && v.weighSettings.manualWeightAdmin) ? "Type weight: admin" : "Type weight: anyone"
            onTapped: componentRoot.app.toggleManualWeightAdmin()
        }
        Btn {
            width: 246; height: 56; size: Theme.fontMd
            selected: !!(v.weighSettings && v.weighSettings.manualTareAdmin)
            text: (v.weighSettings && v.weighSettings.manualTareAdmin) ? "Type tare: admin" : "Type tare: anyone"
            onTapped: componentRoot.app.toggleManualTareAdmin()
        }
    }
    Label { x: 8; y: 408; text: "Till passcodes" }
    Row {
        x: 8
        y: 432
        spacing: 8
        Btn {
            width: 246; height: 64; size: Theme.fontMd
            selected: !!v.customPasscode
            text: v.customPasscode ? "Custom amount passcode: yes" : "Custom amount passcode: no"
            onTapped: componentRoot.app.toggleCustomPasscode()
        }
        Btn {
            width: 246; height: 64; size: Theme.fontMd
            selected: !!v.drawerPasscode
            text: v.drawerPasscode ? "Cash drawer passcode: yes" : "Cash drawer passcode: no"
            onTapped: componentRoot.app.toggleDrawerPasscode()
        }
    }
    Label { x: 8; y: 512; text: "Default invoice terms" }
    Row {
        x: 8
        y: 536
        spacing: 8
        Repeater {
            model: v.invoiceTerms || []
            Btn {
                width: 119; height: 56; size: Theme.fontMd
                selected: (v.invoiceDefaultTerm || "net_30") === modelData.key
                text: modelData.label
                onTapped: componentRoot.app.setInvoiceDefaultTerm(modelData.key)
            }
        }
    }
    Label {
        x: 8; y: 600; width: 500; wrapMode: Text.WordWrap
        font.pixelSize: Theme.fontSm; color: Theme.textMuted
        text: "Pre-selected when putting a sale on an invoice. Can still be changed at checkout."
    }

    Column {
        x: 516
        y: 72
        spacing: 8
        visible: !v.newCode.title
        Label { text: "Admin passcodes" }
        Repeater {
            model: (v.people || []).filter(function(p) { return p.admin })
            Row {
                spacing: 8
                Label { width: 352; height: 56; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: modelData.name }
                Btn { width: 140; text: modelData.set ? "Change" : "Set"; onTapped: componentRoot.app.choosePasscode(modelData.name) }
            }
        }
        Item { width: 1; height: 8 }
        Label { text: "Discount codes, 4 at most" }
        Repeater {
            model: v.codes
            Row {
                spacing: 8
                Label { width: 352; height: 56; verticalAlignment: Text.AlignVCenter; text: modelData.code + "  takes off " + modelData.off }
                Btn { width: 140; text: "Remove"; onTapped: componentRoot.app.removeCode(modelData.code) }
            }
        }
        Btn { width: 500; text: "Add a code"; visible: v.codes.length < 4; onTapped: componentRoot.app.startCode() }
    }
    Item {
        x: 516
        y: 80
        visible: !!v.newCode.title
        Label { width: 492; wrapMode: Text.WordWrap; text: v.newCode.title || "" }
        DiscountEntry { app: componentRoot.app;
            y: 32
            keypadY: 140
            enteringValue: !!v.newCode.code
            byAmount: !!v.newCode.byAmount
            entry: v.entry || ""
        }
        Row {
            y: 508
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelCode() }
            Btn { width: 160; height: 72; primary: true; text: v.newCode.code ? "Save" : "Next"; enabled: v.entry !== ""; reason: v.newCode.code ? "Enter a value" : "Enter a code"; onTapped: componentRoot.app.saveCode() }
        }
    }
    Label { x: 8; y: 720; width: 500; color: Theme.danger; font.bold: true; text: v.message }
}
