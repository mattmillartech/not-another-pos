pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var t: screen.v.taxSettings
    Header { app: screen.app; title: "ADMIN  \u00b7  Settings"; admin: true; bannerRight: 536 }
    Btn { x: 544; y: 4; width: 88; height: 48; text: "Admin"; onTapped: screen.app.go("admin") }
    Btn { x: 640; y: 4; width: 200; height: 48; size: 16; text: "Other payment methods"; onTapped: screen.app.go("methods") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }
    Column {
        x: 16
        y: 68
        enabled: !screen.v.editingStaffLimit
        spacing: 8
        Row {
            spacing: 8
            Btn { width: 276; height: 56; selected: screen.t.enabled; text: screen.t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: screen.app.toggleTax() }
            Btn { width: 276; height: 56; text: "Staff discount limit: " + screen.v.staffLimit; onTapped: screen.app.editStaffDiscountLimit() }
        }
        Btn { width: 560; height: 56; visible: screen.t.enabled; text: screen.t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: screen.app.toggleTaxIncluded() }
        Label { visible: screen.t.enabled; text: "Rates (tap a percentage to change it)" }
        Repeater {
            model: screen.t.enabled ? screen.t.rates : []
            Row {
                id: rateRow
                required property var modelData
                spacing: 8
                Label { width: 160; height: 52; verticalAlignment: Text.AlignVCenter; text: rateRow.modelData.name }
                Btn { width: 140; height: 52; size: 22; text: rateRow.modelData.percent; onTapped: screen.app.editRate(rateRow.modelData.key) }
                Btn { width: 244; height: 52; selected: rateRow.modelData.isDefault; text: rateRow.modelData.isDefault ? "Default for items" : "Make default"; onTapped: screen.app.defaultRate(rateRow.modelData.key) }
            }
        }
        Row {
            spacing: 8
            visible: screen.t.enabled
            Btn { width: 276; height: 56; text: "Add a rate"; enabled: screen.t.rates.length < 5; onTapped: screen.app.addRate() }
            Btn { width: 276; height: 56; selected: screen.t.noDefault; text: "No default rate"; onTapped: screen.app.defaultRate("") }
        }
        Item { width: 1; height: 8 }
        Label { text: "Weighing (when a scale is connected)" }
        Row {
            spacing: 8
            Btn {
                width: 276; height: 56; size: 16
                selected: !!(screen.v.weighSettings && screen.v.weighSettings.manualWeightAdmin)
                text: (screen.v.weighSettings && screen.v.weighSettings.manualWeightAdmin) ? "Type weight: admin" : "Type weight: anyone"
                onTapped: screen.app.toggleManualWeightAdmin()
            }
            Btn {
                width: 276; height: 56; size: 16
                selected: !!(screen.v.weighSettings && screen.v.weighSettings.manualTareAdmin)
                text: (screen.v.weighSettings && screen.v.weighSettings.manualTareAdmin) ? "Type tare: admin" : "Type tare: anyone"
                onTapped: screen.app.toggleManualTareAdmin()
            }
        }
        Btn { width: 560; height: 56; visible: !!screen.v.hasHardware; text: "Printer, drawer and scale"; onTapped: screen.app.go("devices") }
    }
    Column {
        id: codes
        x: 600
        y: 80
        spacing: 8
        visible: !(screen.t.enabled && screen.t.editing !== "") && !screen.v.newCode.title && !screen.v.editingStaffLimit
        Label { text: "Passcodes" }
        Repeater {
            model: screen.v.people
            Row {
                id: personRow
                required property var modelData
                spacing: 8
                Label { width: 100; height: 56; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: personRow.modelData.name }
                Btn { width: 140; text: personRow.modelData.set ? "Change" : "Set"; onTapped: screen.app.choosePasscode(personRow.modelData.name) }
                Btn { width: 140; text: "Remove"; visible: !personRow.modelData.admin; enabled: personRow.modelData.set; onTapped: screen.app.removePasscode(personRow.modelData.name) }
            }
        }
        Item { width: 1; height: 8 }
        Label { text: "Discount codes, 4 at most" }
        Repeater {
            model: screen.v.codes
            Row {
                id: codeRow
                required property var modelData
                spacing: 8
                Label { width: 248; height: 56; verticalAlignment: Text.AlignVCenter; text: codeRow.modelData.code + "  takes off " + codeRow.modelData.off }
                Btn { width: 140; text: "Remove"; onTapped: screen.app.removeCode(codeRow.modelData.code) }
            }
        }
        Btn { width: 396; text: "Add a code"; visible: screen.v.codes.length < 4; onTapped: screen.app.startCode() }
    }
    // Below the longest list: four codes, which is the most, leave this row free.
    Row {
        x: 600
        y: 672
        spacing: 8
        visible: codes.visible
        Btn {
            width: 194; height: 56; size: 16
            selected: !!screen.v.customPasscode
            text: screen.v.customPasscode ? "Custom amount passcode: yes" : "Custom amount passcode: no"
            onTapped: screen.app.toggleCustomPasscode()
        }
        Btn {
            width: 194; height: 56; size: 16
            selected: !!screen.v.drawerPasscode
            text: screen.v.drawerPasscode ? "Cash drawer passcode: yes" : "Cash drawer passcode: no"
            onTapped: screen.app.toggleDrawerPasscode()
        }
    }
    Item {
        x: 620
        y: 80
        visible: !!screen.v.newCode.title
        Label { width: 380; wrapMode: Text.WordWrap; text: screen.v.newCode.title || "" }
        DiscountEntry {
            app: screen.app
            y: 32
            keypadY: 140
            enteringValue: !!screen.v.newCode.code
            byAmount: !!screen.v.newCode.byAmount
            entry: screen.v.entry || ""
        }
        Row {
            y: 508
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelCode() }
            Btn { width: 160; height: 72; primary: true; text: screen.v.newCode.code ? "Save" : "Next"; enabled: screen.v.entry !== ""; onTapped: screen.app.saveCode() }
        }
    }
    Item {
        x: 620
        y: 100
        visible: screen.t.enabled && screen.t.editing !== ""
        Label { text: screen.t.editing + ", percent" }
        Label { y: 28; font.pixelSize: 48; text: (screen.v.entry || "0") + "%" }
        Keypad { app: screen.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelRate() }
            Btn { width: 160; height: 72; primary: true; text: "Save rate"; enabled: screen.v.entry !== ""; onTapped: screen.app.saveRate() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }
    Item {
        x: 620
        y: 100
        visible: !!screen.v.editingStaffLimit
        Label { text: "Staff discount limit (0 means admin only)" }
        Label { y: 28; font.pixelSize: 48; text: (screen.v.entry || "0") + "%" }
        Keypad { app: screen.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 72; primary: true; text: "Save limit"; enabled: screen.v.entry !== ""; onTapped: screen.app.saveStaffDiscountLimit() }
        }
        Label { y: 520; width: 380; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }
    Label { visible: !(screen.t.enabled && screen.t.editing !== "") && !screen.v.editingStaffLimit; x: 16; y: 730; width: 500; color: "#a3261b"; font.bold: true; text: screen.v.message }
}
