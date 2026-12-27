import QtQuick

Item {
    property var t: app.taxView
    property var s: app.settingsView
    Header { title: "ADMIN  \u00b7  Settings"; admin: true; bannerRight: 536 }
    Btn { x: 544; y: 4; width: 88; height: 48; text: "Admin"; onTapped: app.go("admin") }
    Btn { x: 640; y: 4; width: 200; height: 48; size: 16; text: "Other payment methods"; onTapped: app.go("methods") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }
    Column {
        x: 16
        y: 68
        enabled: !s.editingStaffLimit
        spacing: 8
        Row {
            spacing: 8
            Btn { width: 276; height: 56; selected: t.enabled; text: t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: app.toggleTax() }
            Btn { width: 276; height: 56; text: "Staff discount limit: " + s.staffLimit; onTapped: app.editStaffDiscountLimit() }
        }
        Btn { width: 560; height: 56; visible: t.enabled; text: t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: app.toggleTaxIncluded() }
        Label { visible: t.enabled; text: "Rates (tap a percentage to change it)" }
        Repeater {
            model: t.enabled ? t.rates : []
            Row {
                spacing: 8
                Label { width: 160; height: 52; verticalAlignment: Text.AlignVCenter; text: modelData.name }
                Btn { width: 140; height: 52; size: 22; text: modelData.percent; onTapped: app.editRate(modelData.key) }
                Btn { width: 244; height: 52; selected: modelData.isDefault; text: modelData.isDefault ? "Default for items" : "Make default"; onTapped: app.defaultRate(modelData.key) }
            }
        }
        Row {
            spacing: 8
            visible: t.enabled
            Btn { width: 276; height: 56; text: "Add a rate"; enabled: t.rates.length < 5; onTapped: app.addRate() }
            Btn { width: 276; height: 56; selected: t.noDefault; text: "No default rate"; onTapped: app.defaultRate("") }
        }
        Item { width: 1; height: 8 }
        Label { text: "Weighing (when a scale is connected)" }
        Row {
            spacing: 8
            Btn {
                width: 276; height: 56; size: 16
                selected: !!(s.weighSettings && s.weighSettings.manualWeightAdmin)
                text: (s.weighSettings && s.weighSettings.manualWeightAdmin) ? "Type weight: admin" : "Type weight: anyone"
                onTapped: app.toggleManualWeightAdmin()
            }
            Btn {
                width: 276; height: 56; size: 16
                selected: !!(s.weighSettings && s.weighSettings.manualTareAdmin)
                text: (s.weighSettings && s.weighSettings.manualTareAdmin) ? "Type tare: admin" : "Type tare: anyone"
                onTapped: app.toggleManualTareAdmin()
            }
        }
        Btn { width: 560; height: 56; visible: app.hasHardware; text: "Printer, drawer and scale"; onTapped: app.go("devices") }
    }
    Column {
        id: codes
        x: 600
        y: 80
        spacing: 8
        visible: !(t.enabled && t.editing !== "") && !s.newCode.title && !s.editingStaffLimit
        Label { text: "Passcodes" }
        Repeater {
            model: s.people
            Row {
                spacing: 8
                Label { width: 100; height: 56; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: modelData.name }
                Btn { width: 140; text: modelData.set ? "Change" : "Set"; onTapped: app.choosePasscode(modelData.name) }
                Btn { width: 140; text: "Remove"; visible: !modelData.admin; enabled: modelData.set; onTapped: app.removePasscode(modelData.name) }
            }
        }
        Item { width: 1; height: 8 }
        Label { text: "Discount codes, 4 at most" }
        Repeater {
            model: s.codes
            Row {
                spacing: 8
                Label { width: 248; height: 56; verticalAlignment: Text.AlignVCenter; text: modelData.code + "  takes off " + modelData.off }
                Btn { width: 140; text: "Remove"; onTapped: app.removeCode(modelData.code) }
            }
        }
        Btn { width: 396; text: "Add a code"; visible: s.codes.length < 4; onTapped: app.startCode() }
    }
    // Below the longest list: four codes, which is the most, leave this row free.
    Row {
        x: 600
        y: 672
        spacing: 8
        visible: codes.visible
        Btn {
            width: 194; height: 56; size: 16
            selected: !!s.customPasscode
            text: s.customPasscode ? "Custom amount passcode: yes" : "Custom amount passcode: no"
            onTapped: app.toggleCustomPasscode()
        }
        Btn {
            width: 194; height: 56; size: 16
            selected: !!s.drawerPasscode
            text: s.drawerPasscode ? "Cash drawer passcode: yes" : "Cash drawer passcode: no"
            onTapped: app.toggleDrawerPasscode()
        }
    }
    Item {
        x: 620
        y: 80
        visible: !!s.newCode.title
        Label { width: 380; wrapMode: Text.WordWrap; text: s.newCode.title || "" }
        DiscountEntry {
            y: 32
            keypadY: 140
            enteringValue: !!s.newCode.code
            byAmount: !!s.newCode.byAmount
            entry: app.entry || ""
        }
        Row {
            y: 508
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: app.cancelCode() }
            Btn { width: 160; height: 72; primary: true; text: s.newCode.code ? "Save" : "Next"; enabled: app.entry !== ""; onTapped: app.saveCode() }
        }
    }
    Item {
        x: 620
        y: 100
        visible: t.enabled && t.editing !== ""
        Label { text: t.editing + ", percent" }
        Label { y: 28; font.pixelSize: 48; text: (app.entry || "0") + "%" }
        Keypad { y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: app.cancelRate() }
            Btn { width: 160; height: 72; primary: true; text: "Save rate"; enabled: app.entry !== ""; onTapped: app.saveRate() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: app.message }
    }
    Item {
        x: 620
        y: 100
        visible: !!s.editingStaffLimit
        Label { text: "Staff discount limit (0 means admin only)" }
        Label { y: 28; font.pixelSize: 48; text: (app.entry || "0") + "%" }
        Keypad { y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 72; primary: true; text: "Save limit"; enabled: app.entry !== ""; onTapped: app.saveStaffDiscountLimit() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: app.message }
    }
    Label { visible: !(t.enabled && t.editing !== "") && !s.editingStaffLimit; x: 16; y: 730; width: 500; color: "#a3261b"; font.bold: true; text: app.message }
}
