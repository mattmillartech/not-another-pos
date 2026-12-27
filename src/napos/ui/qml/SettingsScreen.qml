import QtQuick

Item {
    property var v: app.view
    property var t: v.taxSettings
    Header { title: "ADMIN  \u00b7  Settings"; admin: true; bannerRight: 492 }
    Btn { x: 500; y: 4; width: 80; height: 48; text: "Admin"; onTapped: app.go("admin") }
    Btn { x: 588; y: 4; width: 72; height: 48; text: "Staff"; onTapped: app.go("staff") }
    Btn { x: 668; y: 4; width: 196; height: 48; size: 16; text: "Other payment methods"; onTapped: app.go("methods") }
    Btn { x: 872; y: 4; width: 144; height: 48; size: 16; text: "Back to sales"; onTapped: app.go("sell") }
    Column {
        x: 16
        y: 68
        enabled: !v.editingStaffLimit
        spacing: 8
        Label { text: "Shop" }
        Row {
            spacing: 8
            Rectangle {
                width: 424; height: 48; radius: 8
                color: "white"
                border.color: "#8b949e"
                Label {
                    x: 12; width: 400; height: 48
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    text: v.shop || ""
                }
            }
            Btn { width: 128; height: 48; text: "Rename"; onTapped: app.renameShop() }
        }
        Label { text: "Cash rounding" }
        Row {
            spacing: 8
            Btn { width: 181; height: 48; size: 16; selected: v.cashStep === 1; text: "No rounding"; onTapped: app.setCashStep(1) }
            Btn { width: 182; height: 48; size: 16; selected: v.cashStep === 5; text: "5 cents"; onTapped: app.setCashStep(5) }
            Btn { width: 181; height: 48; size: 16; selected: v.cashStep === 10; text: "10 cents"; onTapped: app.setCashStep(10) }
        }
        Label { width: 560; font.pixelSize: 15; color: "#4a545e"; text: "Applies to new cash sales, refunds, payouts, and invoices." }
        Row {
            spacing: 8
            Btn { width: 276; height: 48; size: 16; selected: t.enabled; text: t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: app.toggleTax() }
            Btn { width: 276; height: 48; size: 16; text: "Staff discount limit: " + v.staffLimit; onTapped: app.editStaffDiscountLimit() }
        }
        Btn { width: 560; height: 48; visible: t.enabled; text: t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: app.toggleTaxIncluded() }
        Label { visible: t.enabled; text: "Rates (tap a percentage to change it)" }
        Repeater {
            model: t.enabled ? t.rates : []
            Row {
                spacing: 8
                Label { width: 160; height: 48; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: modelData.name }
                Btn { width: 140; height: 48; size: 22; text: modelData.percent; onTapped: app.editRate(modelData.key) }
                Btn { width: 244; height: 48; selected: modelData.isDefault; text: modelData.isDefault ? "Default for items" : "Make default"; onTapped: app.defaultRate(modelData.key) }
            }
        }
        Row {
            spacing: 8
            visible: t.enabled
            Btn { width: 276; height: 48; text: "Add a rate"; enabled: t.rates.length < 5; onTapped: app.addRate() }
            Btn { width: 276; height: 48; selected: t.noDefault; text: "No default rate"; onTapped: app.defaultRate("") }
        }
        Label { text: "Weighing (when a scale is connected)" }
        Row {
            spacing: 8
            Btn {
                width: 276; height: 48; size: 16
                selected: !!(v.weighSettings && v.weighSettings.manualWeightAdmin)
                text: (v.weighSettings && v.weighSettings.manualWeightAdmin) ? "Type weight: admin" : "Type weight: anyone"
                onTapped: app.toggleManualWeightAdmin()
            }
            Btn {
                width: 276; height: 48; size: 16
                selected: !!(v.weighSettings && v.weighSettings.manualTareAdmin)
                text: (v.weighSettings && v.weighSettings.manualTareAdmin) ? "Type tare: admin" : "Type tare: anyone"
                onTapped: app.toggleManualTareAdmin()
            }
        }
        Btn { width: 560; height: 48; visible: !!v.hasHardware; text: "Printer, drawer and scale"; onTapped: app.go("devices") }
    }
    Column {
        id: codes
        x: 600
        y: 68
        spacing: 8
        visible: !(t.enabled && t.editing !== "") && !v.newCode.title && !v.editingStaffLimit
        Label { text: "Staff & passcodes" }
        Label { width: 408; font.pixelSize: 15; color: "#4a545e"; elide: Text.ElideRight; text: v.staffSummary || "" }
        Btn { width: 408; height: 56; text: "Manage staff & passcodes"; onTapped: app.go("staff") }
        Item { width: 1; height: 8 }
        Label { text: "Discount codes, 4 at most" }
        Repeater {
            model: v.codes
            Row {
                spacing: 8
                Label { width: 260; height: 52; verticalAlignment: Text.AlignVCenter; text: modelData.code + "  takes off " + modelData.off }
                Btn { width: 140; height: 52; text: "Remove"; onTapped: app.removeCode(modelData.code) }
            }
        }
        Btn { width: 408; height: 56; text: "Add a code"; visible: v.codes.length < 4; onTapped: app.startCode() }
    }
    // Below the longest list: four codes, which is the most, leave this row free.
    Row {
        x: 600
        y: 672
        spacing: 8
        visible: codes.visible
        Btn {
            width: 200; height: 56; size: 16
            selected: !!v.customPasscode
            text: v.customPasscode ? "Custom amount\npasscode: yes" : "Custom amount\npasscode: no"
            onTapped: app.toggleCustomPasscode()
        }
        Btn {
            width: 200; height: 56; size: 16
            selected: !!v.drawerPasscode
            text: v.drawerPasscode ? "Cash drawer passcode:\nyes" : "Cash drawer passcode:\nno"
            onTapped: app.toggleDrawerPasscode()
        }
    }
    Item {
        x: 620
        y: 80
        visible: !!v.newCode.title
        Label { width: 380; wrapMode: Text.WordWrap; text: v.newCode.title || "" }
        DiscountEntry {
            y: 32
            keypadY: 140
            enteringValue: !!v.newCode.code
            byAmount: !!v.newCode.byAmount
            entry: v.entry || ""
        }
        Row {
            y: 508
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: app.cancelCode() }
            Btn { width: 160; height: 72; primary: true; text: v.newCode.code ? "Save" : "Next"; enabled: v.entry !== ""; onTapped: app.saveCode() }
        }
    }
    Item {
        x: 620
        y: 100
        visible: t.enabled && t.editing !== ""
        Label { text: t.editing + ", percent" }
        Label { y: 28; font.pixelSize: 48; text: (v.entry || "0") + "%" }
        Keypad { y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: app.cancelRate() }
            Btn { width: 160; height: 72; primary: true; text: "Save rate"; enabled: v.entry !== ""; onTapped: app.saveRate() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
    }
    Item {
        x: 620
        y: 100
        visible: !!v.editingStaffLimit
        Label { text: "Staff discount limit (0 means admin only)" }
        Label { y: 28; font.pixelSize: 48; text: (v.entry || "0") + "%" }
        Keypad { y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 72; primary: true; text: "Save limit"; enabled: v.entry !== ""; onTapped: app.saveStaffDiscountLimit() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
    }
    Label { visible: !(t.enabled && t.editing !== "") && !v.editingStaffLimit; x: 16; y: 736; width: 560; color: "#a3261b"; font.bold: true; text: v.message }
}
