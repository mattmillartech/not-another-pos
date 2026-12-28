import QtQuick

// Whether sales tax is charged, and its rates.
Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var t: v.taxSettings
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Sales tax"
        backText: "Settings"
        onBack: screen.app.go("settings")
    }
    Btn { x: 8; y: 72; width: 246; height: 64; selected: screen.t.enabled; text: screen.t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: screen.app.toggleTax() }
    Btn { x: 262; y: 72; width: 246; height: 64; size: Theme.fontMd; visible: screen.t.enabled; text: screen.t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: screen.app.toggleTaxIncluded() }
    Label { x: 8; y: 148; visible: screen.t.enabled; text: "Rates (tap a percentage to change it)" }
    Column {
        x: 8
        y: 176
        spacing: 8
        Repeater {
            model: screen.t.enabled ? screen.t.rates : []
            Row {
                spacing: 8
                Label { width: 152; height: 56; verticalAlignment: Text.AlignVCenter; text: modelData.name }
                Btn { width: 120; height: 56; size: Theme.fontTitle; text: modelData.percent; onTapped: screen.app.editRate(modelData.key) }
                Btn { width: 212; height: 56; selected: modelData.isDefault; text: modelData.isDefault ? "Default for items" : "Make default"; onTapped: screen.app.defaultRate(modelData.key) }
            }
        }
    }
    Row {
        x: 8
        y: 504
        spacing: 8
        visible: screen.t.enabled
        Btn { width: 246; height: 56; text: "Add a rate"; enabled: screen.t.rates.length < 5; onTapped: screen.app.addRate() }
        Btn { width: 246; height: 56; selected: screen.t.noDefault; text: "No default rate"; onTapped: screen.app.defaultRate("") }
    }
    Label {
        x: 8
        y: 568
        width: 500
        visible: screen.t.enabled && screen.t.rates.length >= 5
        font.pixelSize: Theme.fontSm
        color: Theme.textMuted
        text: "Limit of 5 rates"
    }
    Item {
        x: 516
        y: 80
        visible: screen.t.enabled && screen.t.editing !== ""
        Label { text: screen.t.editing + ", percent" }
        Label { y: 28; font.pixelSize: Theme.fontDisplayLg; text: (screen.v.entry || "0") + "%" }
        Keypad { app: screen.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelRate() }
            Btn { width: 160; height: 72; primary: true; text: "Save rate"; enabled: !!screen.t.canSaveRate; reason: screen.t.rateHint ? "0% to 100% only" : "Enter a rate"; onTapped: screen.app.saveRate() }
        }
        Label { y: 520; width: 492; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.v.message || screen.t.rateHint || "" }
    }
    Label { x: 8; y: 720; width: 500; visible: !(screen.t.enabled && screen.t.editing !== ""); color: Theme.danger; font.bold: true; text: screen.v.message }
}
