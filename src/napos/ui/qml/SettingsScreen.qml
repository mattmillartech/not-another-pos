import QtQuick

Item {
    property var v: app.view
    property var t: v.taxSettings
    Header { title: "ADMIN  \u00b7  Settings"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }
    Column {
        x: 16
        y: 80
        spacing: 8
        Btn { width: 560; height: 64; selected: t.enabled; text: t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: app.toggleTax() }
        Btn { width: 560; height: 64; visible: t.enabled; text: t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: app.toggleTaxIncluded() }
        Label { visible: t.enabled; text: "Rates (tap a percentage to change it)" }
        Repeater {
            model: t.enabled ? t.rates : []
            Row {
                spacing: 8
                Label { width: 160; height: 64; verticalAlignment: Text.AlignVCenter; text: modelData.name }
                Btn { width: 140; height: 64; size: 22; text: modelData.percent; onTapped: app.editRate(modelData.key) }
                Btn { width: 244; height: 64; selected: modelData.isDefault; text: modelData.isDefault ? "Default for items" : "Make default"; onTapped: app.defaultRate(modelData.key) }
            }
        }
        Row {
            spacing: 8
            visible: t.enabled
            Btn { width: 276; height: 64; text: "Add a rate"; enabled: t.rates.length < 5; onTapped: app.addRate() }
            Btn { width: 276; height: 64; selected: t.noDefault; text: "No default rate"; onTapped: app.defaultRate("") }
        }
    }
    Column {
        x: 600
        y: 80
        spacing: 8
        visible: !(t.enabled && t.editing !== "")
        Label { text: "Passcodes" }
        Repeater {
            model: v.people
            Row {
                spacing: 8
                Label { width: 100; height: 56; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: modelData.name }
                Btn { width: 140; text: modelData.set ? "Change" : "Set"; onTapped: app.choosePasscode(modelData.name) }
                Btn { width: 140; text: "Remove"; visible: !modelData.admin; enabled: modelData.set; onTapped: app.removePasscode(modelData.name) }
            }
        }
    }
    Item {
        x: 620
        y: 100
        visible: t.enabled && t.editing !== ""
        Label { text: t.editing + ", percent" }
        Label { y: 28; font.pixelSize: 48; text: (v.entry || "0") + "%" }
        Keypad { y: 100 }
        Btn { y: 436; width: 328; height: 72; primary: true; text: "Save rate"; enabled: v.entry !== ""; onTapped: app.saveRate() }
    }
    Label { x: 16; y: 730; width: 500; color: "#a3261b"; font.bold: true; text: v.message }
}
