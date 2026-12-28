import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var t: v.taxSettings
    Header { app: componentRoot.app;
        title: "ADMIN  \u00b7  Settings"
        admin: true
        adminNav: true
        actions: [
            Btn { width: 64; height: 48; text: "Staff"; onTapped: componentRoot.app.go("staff") },
            Btn { width: 100; height: 48; size: 16; text: "Shop & receipts"; onTapped: componentRoot.app.go("shop") },
            Btn { width: 124; height: 48; size: 15; text: "Other payment methods"; onTapped: componentRoot.app.go("methods") }
        ]
    }
    Column {
        x: 16
        y: 68
        enabled: !v.editingStaffLimit
        spacing: 8
        Row {
            spacing: 8
            Btn { width: t.enabled ? 180 : 276; height: 56; size: t.enabled ? 16 : 18; selected: t.enabled; text: t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: componentRoot.app.toggleTax() }
            Btn { width: 184; height: 56; size: 16; visible: t.enabled; text: t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: componentRoot.app.toggleTaxIncluded() }
            Btn { width: t.enabled ? 180 : 276; height: 56; size: t.enabled ? 16 : 18; text: "Staff discount limit: " + v.staffLimit; onTapped: componentRoot.app.editStaffDiscountLimit() }
        }
        Label { visible: t.enabled; text: "Rates (tap a percentage to change it)" }
        Repeater {
            model: t.enabled ? t.rates : []
            Row {
                spacing: 8
                Label { width: 160; height: 52; verticalAlignment: Text.AlignVCenter; text: modelData.name }
                Btn { width: 140; height: 52; size: 22; text: modelData.percent; onTapped: componentRoot.app.editRate(modelData.key) }
                Btn { width: 244; height: 52; selected: modelData.isDefault; text: modelData.isDefault ? "Default for items" : "Make default"; onTapped: componentRoot.app.defaultRate(modelData.key) }
            }
        }
        Row {
            spacing: 8
            visible: t.enabled
            Btn { width: 276; height: 56; text: "Add a rate"; enabled: t.rates.length < 5; reason: "Limit of 5 rates"; onTapped: componentRoot.app.addRate() }
            Btn { width: 276; height: 56; selected: t.noDefault; text: "No default rate"; onTapped: componentRoot.app.defaultRate("") }
        }
        Item { width: 1; height: 8 }
        Label { text: "Weighing (when a scale is connected)" }
        Row {
            spacing: 8
            Btn {
                width: 276; height: 56; size: 16
                selected: !!(v.weighSettings && v.weighSettings.manualWeightAdmin)
                text: (v.weighSettings && v.weighSettings.manualWeightAdmin) ? "Type weight: admin" : "Type weight: anyone"
                onTapped: componentRoot.app.toggleManualWeightAdmin()
            }
            Btn {
                width: 276; height: 56; size: 16
                selected: !!(v.weighSettings && v.weighSettings.manualTareAdmin)
                text: (v.weighSettings && v.weighSettings.manualTareAdmin) ? "Type tare: admin" : "Type tare: anyone"
                onTapped: componentRoot.app.toggleManualTareAdmin()
            }
        }
        Row {
            spacing: 8
            Btn { width: v.canBackUp ? 276 : 560; height: 56; size: v.canBackUp ? 16 : 18; visible: !!v.hasHardware; text: "Printer, drawer and scale"; onTapped: componentRoot.app.go("devices") }
            Btn { width: v.hasHardware ? 276 : 560; height: 56; visible: !!v.canBackUp; text: "Backups"; onTapped: componentRoot.app.go("backups") }
        }
    }
    Column {
        id: codes
        x: 600
        y: 80
        spacing: 8
        visible: !(t.enabled && t.editing !== "") && !v.newCode.title && !v.editingStaffLimit
        Label { text: "Passcodes" }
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
    // Default receipt choice after each sale, above the bottom toggles.
    Column {
        x: 600
        y: 528
        spacing: 8
        visible: codes.visible
        Label { text: "After each sale (default receipt)" }
        Grid {
            columns: 2
            spacing: 8
            Btn {
                width: 194; height: 48; size: 16
                selected: (v.receiptMode || "auto_print") === "auto_print"
                text: "Auto-print"
                onTapped: componentRoot.app.setReceiptMode("auto_print")
            }
            Btn {
                width: 194; height: 48; size: 16
                selected: v.receiptMode === "ask"
                text: "Ask after sale"
                onTapped: componentRoot.app.setReceiptMode("ask")
            }
            Btn {
                width: 194; height: 48; size: 16
                selected: v.receiptMode === "auto_qr"
                text: "Auto-show QR"
                onTapped: componentRoot.app.setReceiptMode("auto_qr")
            }
            Btn {
                width: 194; height: 48; size: 16
                selected: v.receiptMode === "none"
                text: "No receipt by default"
                onTapped: componentRoot.app.setReceiptMode("none")
            }
        }
    }
    // Below the longest list: four codes, which is the most, leave this row free.
    Row {
        x: 600
        y: 672
        spacing: 8
        visible: codes.visible
        Btn {
            width: 127; height: 64; size: 16
            selected: !!v.customPasscode
            text: v.customPasscode ? "Custom amount passcode: yes" : "Custom amount passcode: no"
            onTapped: componentRoot.app.toggleCustomPasscode()
        }
        Btn {
            width: 127; height: 64; size: 16
            selected: !!v.drawerPasscode
            text: v.drawerPasscode ? "Cash drawer passcode: yes" : "Cash drawer passcode: no"
            onTapped: componentRoot.app.toggleDrawerPasscode()
        }
        Btn {
            width: 126; height: 64; size: 16
            selected: (v.cashStep || 1) > 1
            text: (v.cashStep || 1) > 1 ? "Cash rounding: " + v.cashStep + " cents" : "Cash rounding: off"
            onTapped: componentRoot.app.cycleCashStep()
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
    }
    Item {
        x: 620
        y: 100
        visible: t.enabled && t.editing !== ""
        Label { text: t.editing + ", percent" }
        Label { y: 28; font.pixelSize: 48; text: (v.entry || "0") + "%" }
        Keypad { app: componentRoot.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelRate() }
            Btn { width: 160; height: 72; primary: true; text: "Save rate"; enabled: !!t.canSaveRate; reason: t.rateHint ? "0% to 100% only" : "Enter a rate"; onTapped: componentRoot.app.saveRate() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message || t.rateHint || "" }
    }
    Item {
        x: 620
        y: 100
        visible: !!v.editingStaffLimit
        Label { text: "Staff discount limit (0 means admin only)" }
        Label { y: 28; font.pixelSize: 48; text: (v.entry || "0") + "%" }
        Keypad { app: componentRoot.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 72; primary: true; text: "Save limit"; enabled: v.entry !== ""; onTapped: componentRoot.app.saveStaffDiscountLimit() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
    }
    Label { visible: !(t.enabled && t.editing !== "") && !v.editingStaffLimit; x: 16; y: 730; width: 500; color: "#a3261b"; font.bold: true; text: v.message }
}
