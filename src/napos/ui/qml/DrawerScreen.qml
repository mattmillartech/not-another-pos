pragma ComponentBehavior: Bound
import QtQuick

// No button here sits over anything that a second tap could set off underneath: a sale, a
// payment or a record. Done and Cancel lie over the page number of the sale screen.
Rectangle {
    required property Controller app
    id: screen
    property var d: screen.app.closing.drawerView
    readonly property int footerY: 668
    readonly property int footerHeight: 72
    color: Theme.canvasBg
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched

    Header { app: screen.app; title: "Cash drawer"; admin: !!screen.d.admin }

    Item {
        anchors.fill: parent
        visible: !screen.d.done

        Row {
            x: 24
            y: 72
            spacing: 8
            Btn { width: 180; selected: screen.d.kind === "no_sale"; text: "No-Sale"; onTapped: screen.app.closing.drawerKind("no_sale") }
            Btn { width: 180; selected: screen.d.kind === "cash_drop"; text: "Cash Drop"; onTapped: screen.app.closing.drawerKind("cash_drop") }
            Btn { width: 180; selected: screen.d.kind === "float_top_up"; text: "Float Top-Up"; onTapped: screen.app.closing.drawerKind("float_top_up") }
        }

        Column {
            x: 24
            y: 152
            spacing: 8
            Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: "Reason" }
            ReasonPicker {
                reasons: screen.d.reasons
                reason: screen.d.reason || ""
                buttonWidth: 556
                customObjectName: "drawerCustomReasonBtn"
                onReasonPicked: function(value) { screen.app.closing.drawerReason(value) }
                onCustomTapped: screen.app.closing.drawerTypeReason()
            }
        }

        Column {
            x: 620
            y: 152
            spacing: 8
            visible: !!screen.d.needsAmount
            Label { text: screen.d.kind === "cash_drop" ? "Cash taken out of the drawer" : "Cash put in the drawer" }
            Label { font.pixelSize: Theme.fontDisplayLg; text: (screen.app.currency && screen.app.currency.entry) || "" }
            Keypad { app: screen.app; allowDecimal: !!(screen.app.currency && screen.app.currency.allowDecimal) }
        }
        Label {
            x: 620
            y: 152
            width: 380
            visible: !screen.d.needsAmount
            wrapMode: Text.WordWrap
            text: "Opens the drawer without a sale. The cash in it does not change, but the opening is recorded."
        }

        Label {
            x: 620
            y: 576
            width: 380
            height: 84
            wrapMode: Text.WordWrap
            maximumLineCount: 3
            color: screen.d.message ? Theme.danger : Theme.textMuted
            font.bold: !!screen.d.message
            text: screen.d.message || screen.d.hint || ""
        }
        Btn {
            x: 620
            y: screen.footerY
            width: 216
            height: screen.footerHeight
            primary: true
            text: screen.d.confirmText || ""
            enabled: !!screen.d.canConfirm
            onTapped: screen.app.closing.drawerConfirm()
        }
    }

    Rectangle {
        x: 24
        y: screen.footerY - 8
        width: 976
        height: 1
        color: Theme.surfacePressed
    }

    Column {
        x: 212
        y: 240
        width: 600
        spacing: 16
        visible: !!screen.d.done
        Label { width: 600; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontH1; font.bold: true; text: screen.d.done || "" }
        Label { width: 600; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontTitle; text: screen.d.message || "" }
    }
    Btn {
        x: 212
        y: screen.footerY
        width: 192
        height: screen.footerHeight
        text: screen.d.done ? "Done" : "Cancel"
        onTapped: screen.app.closing.drawerCancel()
    }

    ModalOverlay {
        visible: !!screen.d.asking
        dialogWidth: 520
        dialogHeight: 240
        dialogVerticalOffset: 96  // its buttons clear the reasons underneath
        Label { x: 24; y: 24; width: 472; wrapMode: Text.WordWrap; maximumLineCount: 4; font.pixelSize: Theme.fontTitle; text: screen.d.asking || "" }
        Btn { x: 24; y: 144; width: 228; height: 72; text: "Go back"; onTapped: screen.app.closing.drawerAnswer(false) }
        Btn { x: 268; y: 144; width: 228; height: 72; primary: true; text: "Record it anyway"; onTapped: screen.app.closing.drawerAnswer(true) }
    }
}
