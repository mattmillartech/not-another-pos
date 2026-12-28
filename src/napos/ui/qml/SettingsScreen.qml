import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var t: v.taxSettings
    readonly property bool compact: !!(t.enabled && t.rates && t.rates.length >= 4)
    readonly property int btnH: compact ? 50 : 56
    readonly property int rateH: compact ? 44 : 52
    Header {
        app: componentRoot.app
        title: "ADMIN  \u00b7  Settings"
        admin: true
        adminNav: true
    }
    Column {
        x: 16
        y: 68
        spacing: componentRoot.compact ? 6 : 8
        Row {
            spacing: 8
            Btn { width: 276; height: componentRoot.btnH; size: 18; selected: t.enabled; text: t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: componentRoot.app.toggleTax() }
            Btn { width: 276; height: componentRoot.btnH; size: 16; visible: t.enabled; text: t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: componentRoot.app.toggleTaxIncluded() }
        }
        Label { visible: t.enabled; text: "Rates (tap a percentage to change it)" }
        Repeater {
            model: t.enabled ? t.rates : []
            Row {
                spacing: 8
                Label { width: 160; height: componentRoot.rateH; verticalAlignment: Text.AlignVCenter; text: modelData.name }
                Btn { width: 140; height: componentRoot.rateH; size: 22; text: modelData.percent; onTapped: componentRoot.app.editRate(modelData.key) }
                Btn { width: 244; height: componentRoot.rateH; selected: modelData.isDefault; text: modelData.isDefault ? "Default for items" : "Make default"; onTapped: componentRoot.app.defaultRate(modelData.key) }
            }
        }
        Row {
            spacing: 8
            visible: t.enabled
            Btn { width: 276; height: componentRoot.btnH; text: "Add a rate"; enabled: t.rates.length < 5; reason: "Limit of 5 rates"; onTapped: componentRoot.app.addRate() }
            Btn { width: 276; height: componentRoot.btnH; selected: t.noDefault; text: "No default rate"; onTapped: componentRoot.app.defaultRate("") }
        }
        Item { width: 1; height: componentRoot.compact ? 2 : 8 }
        Label { text: "Weighing (when a scale is connected)" }
        Row {
            spacing: 8
            Btn {
                width: 276; height: componentRoot.btnH; size: 16
                selected: !!(v.weighSettings && v.weighSettings.manualWeightAdmin)
                text: (v.weighSettings && v.weighSettings.manualWeightAdmin) ? "Type weight: admin" : "Type weight: anyone"
                onTapped: componentRoot.app.toggleManualWeightAdmin()
            }
            Btn {
                width: 276; height: componentRoot.btnH; size: 16
                selected: !!(v.weighSettings && v.weighSettings.manualTareAdmin)
                text: (v.weighSettings && v.weighSettings.manualTareAdmin) ? "Type tare: admin" : "Type tare: anyone"
                onTapped: componentRoot.app.toggleManualTareAdmin()
            }
        }
        Item { width: 1; height: componentRoot.compact ? 2 : 8 }
        Label { text: "More settings" }
        Row {
            spacing: 8
            Btn { width: 276; height: componentRoot.btnH; size: 16; text: "Staff"; onTapped: componentRoot.app.go("staff") }
            Btn { width: 276; height: componentRoot.btnH; size: 16; text: "Shop & receipts"; onTapped: componentRoot.app.go("shop") }
        }
        Row {
            spacing: 8
            Btn {
                width: (v.hasHardware && v.canBackUp) ? 200 : 276
                height: componentRoot.btnH
                size: 16
                text: "Other payment methods"
                onTapped: componentRoot.app.go("methods")
            }
            Btn {
                width: v.canBackUp ? 212 : 276
                height: componentRoot.btnH
                size: 16
                visible: !!v.hasHardware
                text: "Printer, drawer and scale"
                onTapped: componentRoot.app.go("devices")
            }
            Btn {
                width: v.hasHardware ? 132 : 276
                height: componentRoot.btnH
                size: 16
                visible: !!v.canBackUp
                text: "Backups"
                onTapped: componentRoot.app.go("backups")
            }
        }
    }
    Column {
        id: codes
        x: 600
        y: 72
        spacing: 8
        visible: !(t.enabled && t.editing !== "") && !v.newCode.title
        Column {
            spacing: 2
            Label { text: "Admin passcodes" }
            Label { font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Cashier passcodes are managed in Staff." }
        }
        Repeater {
            model: (v.people || []).filter(function(p) { return p.admin })
            Row {
                spacing: 8
                Label { width: 100; height: 56; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: modelData.name }
                Btn { width: 140; text: modelData.set ? "Change" : "Set"; onTapped: componentRoot.app.choosePasscode(modelData.name) }
            }
        }
        Item { width: 1; height: 8 }
        Label { text: "Discount codes, 4 at most" }
        Repeater {
            model: v.codes
            Row {
                spacing: 8
                Label { width: 248; height: 56; verticalAlignment: Text.AlignVCenter; text: modelData.code + "  takes off " + modelData.off }
                Btn { width: 140; text: "Remove"; onTapped: componentRoot.app.removeCode(modelData.code) }
            }
        }
        Btn { width: 396; text: "Add a code"; visible: v.codes.length < 4; onTapped: componentRoot.app.startCode() }
    }
    // Below the longest list: four codes, which is the most, leave this section free.
    Column {
        x: 600
        y: 642
        spacing: 8
        visible: codes.visible
        Label { text: "Till passcodes" }
        Row {
            spacing: 8
            Btn {
                width: 194; height: 64; size: 16
                selected: !!v.customPasscode
                text: v.customPasscode ? "Custom amount passcode: yes" : "Custom amount passcode: no"
                onTapped: componentRoot.app.toggleCustomPasscode()
            }
            Btn {
                width: 194; height: 64; size: 16
                selected: !!v.drawerPasscode
                text: v.drawerPasscode ? "Cash drawer passcode: yes" : "Cash drawer passcode: no"
                onTapped: componentRoot.app.toggleDrawerPasscode()
            }
        }
    }
    Item {
        x: 620
        y: 80
        visible: !!v.newCode.title
        Label { width: 380; wrapMode: Text.WordWrap; text: v.newCode.title || "" }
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
        Label { y: 592; width: 380; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: v.message }
    }
    Item {
        x: 620
        y: 100
        visible: t.enabled && t.editing !== ""
        Label { text: t.editing + ", percent" }
        Label { y: 28; font.pixelSize: Theme.fontDisplayLg; text: (v.entry || "0") + "%" }
        Keypad { app: componentRoot.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelRate() }
            Btn { width: 160; height: 72; primary: true; text: "Save rate"; enabled: !!t.canSaveRate; reason: t.rateHint ? "0% to 100% only" : "Enter a rate"; onTapped: componentRoot.app.saveRate() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: v.message || t.rateHint || "" }
    }
    Label { visible: !(t.enabled && t.editing !== "") && !v.newCode.title; x: 16; y: 730; width: 560; color: Theme.danger; font.bold: true; text: v.message }
}
