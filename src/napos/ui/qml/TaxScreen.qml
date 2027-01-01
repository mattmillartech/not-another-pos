pragma ComponentBehavior: Bound
import QtQuick

// Whether sales tax is charged, and its rates.
Item {
    id: screen
    required property Controller app
    property var s: screen.app.status
    property var t: screen.app.taxSettings.view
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
    Btn { x: 16; y: 72; width: 238; height: 64; selected: screen.t.enabled; text: screen.t.enabled ? "Charge sales tax: yes" : "Charge sales tax: no"; onTapped: screen.app.taxSettings.toggleTax() }
    Btn { x: 262; y: 72; width: 238; height: 64; size: Theme.fontMd; visible: screen.t.enabled; text: screen.t.included ? "Shelf prices include tax" : "Tax is added to shelf prices"; onTapped: screen.app.taxSettings.toggleTaxIncluded() }
    Label { x: 16; y: 148; width: 484; visible: screen.t.enabled; text: "Rates (tap a percentage to change it)" }
    Column {
        x: 16
        y: 176
        spacing: 8
        Repeater {
            model: screen.t.enabled ? screen.t.rates : []
            Row {
                id: delegateItem
                required property var modelData
                spacing: 8
                Label { width: 144; height: 56; verticalAlignment: Text.AlignVCenter; text: delegateItem.modelData.name }
                Btn { width: 120; height: 56; size: Theme.fontTitle; text: delegateItem.modelData.percent; onTapped: screen.app.taxSettings.editRate(delegateItem.modelData.key) }
                Btn { width: 204; height: 56; selected: delegateItem.modelData.isDefault; text: delegateItem.modelData.isDefault ? "Default for items" : "Make default"; onTapped: screen.app.taxSettings.defaultRate(delegateItem.modelData.key) }
            }
        }
    }
    Row {
        x: 16
        y: 504
        spacing: 8
        visible: screen.t.enabled
        Btn { width: 238; height: 56; text: "Add a rate"; enabled: screen.t.rates.length < 5; reason: "Limit of 5 rates"; onTapped: screen.app.taxSettings.addRate() }
        Btn { width: 238; height: 56; selected: screen.t.noDefault; text: "No default rate"; onTapped: screen.app.taxSettings.defaultRate("") }
    }
    Item {
        objectName: "taxRateEditor"
        x: 524
        y: 72
        width: 484
        visible: screen.t.enabled && screen.t.editing !== ""
        Label { objectName: "taxRateEditorHeading"; width: 484; text: screen.t.editing + ", percent" }
        Label { y: 28; width: 484; font.pixelSize: Theme.fontDisplayLg; text: (screen.t.entry || "0") + "%" }
        Keypad { app: screen.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.taxSettings.cancelRate() }
            Btn { width: 160; height: 72; primary: true; text: "Save rate"; enabled: !!screen.t.canSaveRate; reason: screen.t.rateHint ? "0% to 100% only" : "Enter a rate"; onTapped: screen.app.taxSettings.saveRate() }
        }
        Label { y: 520; width: 484; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.s.message || screen.t.rateHint || "" }
    }
    Label { objectName: "taxErrorLabel"; x: 16; y: 720; width: 484; wrapMode: Text.WordWrap; visible: !(screen.t.enabled && screen.t.editing !== ""); color: Theme.danger; font.bold: true; text: screen.s.message }
}
