pragma ComponentBehavior: Bound
import QtQuick

// The links to each part of the settings, the switches that have no page of their own, and passcodes.
Item {
    id: componentRoot
    required property Controller app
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
    Btn { x: 8; y: 88; width: 246; height: 64; text: "Sales tax: " + (componentRoot.v.taxSettings.enabled ? "on" : "off"); onTapped: componentRoot.app.go("tax") }
    Btn { x: 262; y: 88; width: 246; height: 64; text: "Staff"; onTapped: componentRoot.app.go("staff") }
    Btn { x: 8; y: 160; width: 246; height: 64; text: "Shop & receipts"; onTapped: componentRoot.app.go("shop") }
    Btn { x: 262; y: 160; width: 246; height: 64; text: "Other payment methods"; onTapped: componentRoot.app.go("methods") }
    Btn { x: 8; y: 232; width: 246; height: 64; visible: !!componentRoot.v.hasHardware; text: "Printer, drawer and scale"; onTapped: componentRoot.app.go("devices") }
    Btn { x: 262; y: 232; width: 246; height: 64; visible: !!componentRoot.v.canBackUp; text: "Backups"; onTapped: componentRoot.app.go("backups") }

    Label { x: 8; y: 312; text: "Weighing (when a scale is connected)" }
    Row {
        x: 8
        y: 336
        spacing: 8
        Btn {
            width: 246; height: 56; size: Theme.fontMd
            selected: !!(componentRoot.v.weighSettings && componentRoot.v.weighSettings.manualWeightAdmin)
            text: (componentRoot.v.weighSettings && componentRoot.v.weighSettings.manualWeightAdmin) ? "Manual weight: admin" : "Manual weight: anyone"
            onTapped: componentRoot.app.toggleManualWeightAdmin()
        }
        Btn {
            width: 246; height: 56; size: Theme.fontMd
            selected: !!(componentRoot.v.weighSettings && componentRoot.v.weighSettings.manualTareAdmin)
            text: (componentRoot.v.weighSettings && componentRoot.v.weighSettings.manualTareAdmin) ? "Manual tare: admin" : "Manual tare: anyone"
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
            selected: !!componentRoot.v.customPasscode
            text: componentRoot.v.customPasscode ? "Custom amount passcode: yes" : "Custom amount passcode: no"
            onTapped: componentRoot.app.toggleCustomPasscode()
        }
        Btn {
            width: 246; height: 64; size: Theme.fontMd
            selected: !!componentRoot.v.drawerPasscode
            text: componentRoot.v.drawerPasscode ? "Cash drawer passcode: yes" : "Cash drawer passcode: no"
            onTapped: componentRoot.app.closing.toggleDrawerPasscode()
        }
    }
    Btn {
        x: 8
        y: 512
        width: 246
        height: 64
        text: "Theme & branding"
        note: componentRoot.v.themeName || "Classic NAPOS"
        onTapped: componentRoot.app.go("branding")
    }
    Btn {
        x: 262
        y: 512
        width: 246
        height: 64
        text: componentRoot.v.promoCount ? "Promotions (" + componentRoot.v.promoCount + ")" : "Promotions"
        onTapped: componentRoot.app.go("promotions")
    }
    Btn {
        x: 8
        y: 584
        width: 500
        height: 64
        text: "Config export & import"
        note: "Portable settings without sales"
        onTapped: componentRoot.app.go("config")
    }

    Column {
        x: 516
        y: 72
        spacing: 8
        visible: !componentRoot.v.newCode.title
        Label { text: "Admin passcodes" }
        Repeater {
            model: (componentRoot.v.people || []).filter(function(p) { return p.admin })
            Row {
                id: delegateItem
                required property var modelData
                spacing: 8
                Label { width: 352; height: 56; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: delegateItem.modelData.name }
                Btn { width: 140; text: delegateItem.modelData.set ? "Change" : "Set"; onTapped: componentRoot.app.choosePasscode(delegateItem.modelData.name) }
            }
        }
        Item { width: 1; height: 8 }
        Label { text: "Discount codes, 4 at most" }
        Repeater {
            model: componentRoot.v.codes
            Row {
                id: delegateItem2
                required property var modelData
                spacing: 8
                Label { width: 352; height: 56; verticalAlignment: Text.AlignVCenter; text: delegateItem2.modelData.code + "  takes off " + delegateItem2.modelData.off }
                Btn { width: 140; text: "Remove"; onTapped: componentRoot.app.removeCode(delegateItem2.modelData.code) }
            }
        }
        Btn { width: 500; text: "Add a code"; visible: componentRoot.v.codes.length < 4; onTapped: componentRoot.app.startCode() }
    }
    Item {
        x: 516
        y: 80
        visible: !!componentRoot.v.newCode.title
        Label { width: 492; wrapMode: Text.WordWrap; text: componentRoot.v.newCode.title || "" }
        DiscountEntry { app: componentRoot.app;
            y: 32
            keypadY: 140
            enteringValue: !!componentRoot.v.newCode.code
            byAmount: !!componentRoot.v.newCode.byAmount
            entry: componentRoot.v.entry || ""
        }
        Row {
            y: 508
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelCode() }
            Btn { width: 160; height: 72; primary: true; text: componentRoot.v.newCode.code ? "Save" : "Next"; enabled: componentRoot.v.entry !== ""; reason: componentRoot.v.newCode.code ? "Enter a value" : "Enter a code"; onTapped: componentRoot.app.saveCode() }
        }
    }
    Label { x: 8; y: 720; width: 500; color: Theme.danger; font.bold: true; text: componentRoot.v.message }
}
