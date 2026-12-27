pragma ComponentBehavior: Bound
import QtQuick

// No button here sits over anything that a second tap could set off underneath: a sale, a
// payment or a record. Done and Cancel lie over the page number of the sale screen.
Rectangle {
    id: screen
    required property var app
    property var v: screen.app.view
    property var d: screen.v.drawer
    color: "#eef1f4"
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched

    Header { app: screen.app; title: "Cash drawer"; admin: !!screen.d.admin }

    Item {
        anchors.fill: parent
        visible: !screen.d.done

        Row {
            x: 24
            y: 72
            spacing: 8
            Btn { width: 180; selected: screen.d.kind === "no_sale"; text: "No-Sale"; onTapped: screen.app.drawerKind("no_sale") }
            Btn { width: 180; selected: screen.d.kind === "cash_drop"; text: "Cash Drop"; onTapped: screen.app.drawerKind("cash_drop") }
            Btn { width: 180; selected: screen.d.kind === "float_top_up"; text: "Float Top-Up"; onTapped: screen.app.drawerKind("float_top_up") }
        }

        Column {
            x: 24
            y: 152
            spacing: 8
            Label { font.pixelSize: 22; font.bold: true; text: "Reason" }
            Rectangle {
                width: 556
                height: 56
                radius: 8
                color: "white"
                border.color: screen.d.reason ? "#1f3b57" : "#8b949e"
                Label {
                    x: 16
                    width: 524
                    anchors.verticalCenter: parent.verticalCenter
                    font.pixelSize: 22
                    color: screen.d.reason ? "#16202a" : "#5b6670"
                    text: screen.d.reason || "Pick or type one"
                }
            }
            Repeater {
                model: screen.d.reasons || []
                Btn { required property var modelData; width: 556; selected: screen.d.reason === modelData; text: modelData; onTapped: screen.app.drawerReason(modelData) }
            }
            Btn { width: 556; text: "Type another reason"; onTapped: screen.app.drawerTypeReason() }
        }

        Column {
            x: 620
            y: 152
            spacing: 8
            visible: !!screen.d.needsAmount
            Label { text: screen.d.kind === "cash_drop" ? "Cash taken out of the drawer" : "Cash put in the drawer" }
            Label { font.pixelSize: 48; text: "$" + (screen.v.entry || "0") }
            Keypad { app: screen.app }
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
            color: screen.d.message ? "#a3261b" : "#4a545e"
            font.bold: !!screen.d.message
            text: screen.d.message || screen.d.hint || ""
        }
        Btn { x: 620; y: 668; width: 216; height: 72; primary: true; text: screen.d.confirmText || ""; enabled: !!screen.d.canConfirm; onTapped: screen.app.drawerConfirm() }
    }

    Column {
        x: 212
        y: 240
        width: 600
        spacing: 16
        visible: !!screen.d.done
        Label { width: 600; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: 32; font.bold: true; text: screen.d.done || "" }
        Label { width: 600; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: 22; text: screen.d.message || "" }
    }
    Btn { x: 212; y: 668; width: 192; height: 72; text: screen.d.done ? "Done" : "Cancel"; onTapped: screen.app.drawerCancel() }

    Rectangle {
        anchors.fill: parent
        visible: !!screen.d.asking
        color: "#99000000"
        MouseArea { anchors.fill: parent }
        Rectangle {
            anchors.centerIn: parent
            anchors.verticalCenterOffset: 96  // its buttons clear the reasons underneath
            width: 520
            height: 240
            radius: 12
            color: "white"
            Label { x: 24; y: 24; width: 472; wrapMode: Text.WordWrap; maximumLineCount: 4; font.pixelSize: 22; text: screen.d.asking || "" }
            Btn { x: 24; y: 144; width: 228; height: 72; text: "Go back"; onTapped: screen.app.drawerAnswer(false) }
            Btn { x: 268; y: 144; width: 228; height: 72; primary: true; text: "Record it anyway"; onTapped: screen.app.drawerAnswer(true) }
        }
    }
}
