import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var t: v.taxSettings
    Header { app: componentRoot.app; title: "ADMIN  \u00b7  Settings"; admin: true; adminNav: true }
    AdminNavBar { app: componentRoot.app; active: "settings" }
    SettingsNav { app: componentRoot.app; active: "settings" }
    Column {
        x: 192
        y: 120
        enabled: !v.editingStaffLimit
        spacing: 8
        Row {
            spacing: 8
            Btn { width: t.enabled ? 146 : 222; height: 56; size: t.enabled ? 15 : 17; selected: t.enabled; text: t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: componentRoot.app.toggleTax() }
            Btn { width: 146; height: 56; size: 15; visible: t.enabled; text: t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: componentRoot.app.toggleTaxIncluded() }
            Btn { width: t.enabled ? 146 : 222; height: 56; size: t.enabled ? 15 : 17; text: "Staff discount limit: " + v.staffLimit; onTapped: componentRoot.app.editStaffDiscountLimit() }
        }
        Label { visible: t.enabled; text: "Rates (tap a percentage to change it)" }
        Repeater {
            model: t.enabled ? t.rates : []
            Row {
                spacing: 8
                Label { width: 120; height: 50; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: modelData.name }
                Btn { width: 112; height: 50; size: 22; text: modelData.percent; onTapped: componentRoot.app.editRate(modelData.key) }
                Btn { width: 204; height: 50; size: 17; selected: modelData.isDefault; text: modelData.isDefault ? "Default for items" : "Make default"; onTapped: componentRoot.app.defaultRate(modelData.key) }
            }
        }
        Row {
            spacing: 8
            visible: t.enabled
            Btn { width: 222; height: 52; size: 17; text: "Add a rate"; enabled: t.rates.length < 5; reason: "Limit of 5 rates"; onTapped: componentRoot.app.addRate() }
            Btn { width: 222; height: 52; size: 17; selected: t.noDefault; text: "No default rate"; onTapped: componentRoot.app.defaultRate("") }
        }
        Item { width: 1; height: 6 }
        Label { text: "Weighing (when a scale is connected)" }
        Row {
            spacing: 8
            Btn {
                width: 222; height: 52; size: 16
                selected: !!(v.weighSettings && v.weighSettings.manualWeightAdmin)
                text: (v.weighSettings && v.weighSettings.manualWeightAdmin) ? "Type weight: admin" : "Type weight: anyone"
                onTapped: componentRoot.app.toggleManualWeightAdmin()
            }
            Btn {
                width: 222; height: 52; size: 16
                selected: !!(v.weighSettings && v.weighSettings.manualTareAdmin)
                text: (v.weighSettings && v.weighSettings.manualTareAdmin) ? "Type tare: admin" : "Type tare: anyone"
                onTapped: componentRoot.app.toggleManualTareAdmin()
            }
        }
    }
    Column {
        id: codes
        x: 660
        y: 120
        spacing: 8
        visible: !(t.enabled && t.editing !== "") && !v.newCode.title && !v.editingStaffLimit
        Label { text: "Passcodes" }
        Repeater {
            model: (v.people || []).filter(function(p) { return p.admin })
            Row {
                spacing: 8
                Label { width: 100; height: 52; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: modelData.name }
                Btn { width: 140; height: 52; text: modelData.set ? "Change" : "Set"; onTapped: componentRoot.app.choosePasscode(modelData.name) }
            }
        }
        Item { width: 1; height: 6 }
        Label { text: "Discount codes, 4 at most" }
        Repeater {
            model: v.codes
            Row {
                spacing: 8
                Label { width: 228; height: 52; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: modelData.code + "  takes off " + modelData.off }
                Btn { width: 120; height: 52; text: "Remove"; onTapped: componentRoot.app.removeCode(modelData.code) }
            }
        }
        Btn { width: 356; height: 52; text: "Add a code"; visible: v.codes.length < 4; onTapped: componentRoot.app.startCode() }
    }
    // Below the longest list: four codes, which is the most, leave this row free.
    Row {
        x: 660
        y: 672
        spacing: 8
        visible: codes.visible
        Btn {
            width: 113; height: 64; size: 15
            selected: !!v.customPasscode
            text: v.customPasscode ? "Custom amount passcode: yes" : "Custom amount passcode: no"
            onTapped: componentRoot.app.toggleCustomPasscode()
        }
        Btn {
            width: 113; height: 64; size: 15
            selected: !!v.drawerPasscode
            text: v.drawerPasscode ? "Cash drawer passcode: yes" : "Cash drawer passcode: no"
            onTapped: componentRoot.app.toggleDrawerPasscode()
        }
        Btn {
            width: 114; height: 64; size: 15
            selected: (v.cashStep || 1) > 1
            text: (v.cashStep || 1) > 1 ? "Cash rounding: " + v.cashStep + " cents" : "Cash rounding: off"
            onTapped: componentRoot.app.cycleCashStep()
        }
    }
    Item {
        x: 660
        y: 120
        visible: !!v.newCode.title
        Label { width: 356; wrapMode: Text.WordWrap; text: v.newCode.title || "" }
        DiscountEntry { app: componentRoot.app;
            y: 32
            keypadY: 136
            enteringValue: !!v.newCode.code
            byAmount: !!v.newCode.byAmount
            entry: v.entry || ""
        }
        Row {
            y: 500
            spacing: 8
            Btn { width: 160; height: 64; text: "Cancel"; onTapped: componentRoot.app.cancelCode() }
            Btn { width: 160; height: 64; primary: true; text: v.newCode.code ? "Save" : "Next"; enabled: v.entry !== ""; reason: v.newCode.code ? "Enter a value" : "Enter a code"; onTapped: componentRoot.app.saveCode() }
        }
    }
    Item {
        x: 660
        y: 120
        visible: t.enabled && t.editing !== ""
        Label { width: 356; elide: Text.ElideRight; text: t.editing + ", percent" }
        Label { y: 28; font.pixelSize: 48; text: (v.entry || "0") + "%" }
        Keypad { app: componentRoot.app; y: 96 }
        Row {
            y: 428
            spacing: 8
            Btn { width: 160; height: 64; text: "Cancel"; onTapped: componentRoot.app.cancelRate() }
            Btn { width: 160; height: 64; primary: true; text: "Save rate"; enabled: !!t.canSaveRate; reason: t.rateHint ? "0% to 100% only" : "Enter a rate"; onTapped: componentRoot.app.saveRate() }
        }
        Label { y: 504; width: 356; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message || t.rateHint || "" }
    }
    Item {
        x: 660
        y: 120
        visible: !!v.editingStaffLimit
        Label { width: 356; wrapMode: Text.WordWrap; text: "Staff discount limit (0 means admin only)" }
        Label { y: 44; font.pixelSize: 48; text: (v.entry || "0") + "%" }
        Keypad { app: componentRoot.app; y: 112 }
        Row {
            y: 444
            spacing: 8
            Btn { width: 160; height: 64; text: "Cancel"; onTapped: componentRoot.app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 64; primary: true; text: "Save limit"; enabled: v.entry !== ""; onTapped: componentRoot.app.saveStaffDiscountLimit() }
        }
        Label { y: 520; width: 356; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
    }
    Label { visible: !(t.enabled && t.editing !== "") && !v.editingStaffLimit; x: 192; y: 730; width: 452; color: "#a3261b"; font.bold: true; text: v.message }
}
