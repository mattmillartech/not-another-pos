import QtQuick

Rectangle {
    id: screen
    property var v: app.view
    property var d: v.drawer
    color: "#eef1f4"
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched

    Header { title: "Cash drawer  \u00b7  " + (screen.d.title || ""); admin: !!screen.d.admin }
    Btn { x: 896; y: 4; width: 120; height: 48; text: "Cancel"; onTapped: app.drawerCancel() }

    Row {
        x: 24
        y: 72
        spacing: 8
        Btn { width: 180; height: 56; selected: screen.d.kind === "no_sale"; text: "No-Sale"; onTapped: app.drawerKind("no_sale") }
        Btn { width: 180; height: 56; selected: screen.d.kind === "cash_drop"; text: "Cash Drop"; onTapped: app.drawerKind("cash_drop") }
        Btn { width: 180; height: 56; selected: screen.d.kind === "float_top_up"; text: "Float Top-Up"; onTapped: app.drawerKind("float_top_up") }
    }

    Column {
        x: 24
        y: 152
        width: 556
        spacing: 12

        Label { font.pixelSize: 22; font.bold: true; text: "Reason (required)" }
        Rectangle {
            width: 556
            height: 64
            radius: 8
            color: "white"
            border.color: screen.d.reason ? "#1f3b57" : "#8b949e"
            Label {
                x: 16
                width: 524
                anchors.verticalCenter: parent.verticalCenter
                elide: Text.ElideRight
                font.pixelSize: 22
                color: screen.d.reason ? "#16202a" : "#5b6670"
                text: screen.d.reason || "Pick a reason below or type one"
            }
        }
        Column {
            spacing: 8
            Repeater {
                model: screen.d.reasons || []
                Btn {
                    width: 556
                    height: 56
                    selected: screen.d.reason === modelData
                    text: modelData
                    onTapped: app.drawerReason(modelData)
                }
            }
        }
        Btn { width: 556; height: 56; text: "Type custom reason"; onTapped: app.drawerTypeReason() }
        Label {
            width: 556
            wrapMode: Text.WordWrap
            font.pixelSize: 18
            color: screen.d.message ? "#a3261b" : "#4a545e"
            font.bold: !!screen.d.message
            text: screen.d.message || screen.d.hint || ""
        }
    }

    Column {
        x: 620
        y: 152
        spacing: 8
        visible: !!screen.d.needsAmount
        Label { text: screen.d.kind === "cash_drop" ? "Amount removed from drawer" : "Amount added to drawer" }
        Label { font.pixelSize: 48; text: "$" + (v.entry || "0") }
        Keypad { }
    }

    Rectangle {
        x: 620
        y: 152
        width: 328
        height: 180
        radius: 10
        color: "white"
        border.color: "#c3cad1"
        visible: !screen.d.needsAmount
        Column {
            anchors.centerIn: parent
            spacing: 8
            Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; font.bold: true; text: "No-Sale Open" }
            Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; font.bold: true; text: "$0.00" }
            Label { anchors.horizontalCenter: parent.horizontalCenter; color: "#4a545e"; text: "Logged without changing cash" }
        }
    }

    Row {
        x: 620
        y: 668
        spacing: 8
        Btn { width: 120; height: 72; text: "Cancel"; onTapped: app.drawerCancel() }
        Btn { width: 200; height: 72; primary: true; text: screen.d.confirmText || "Confirm"; enabled: !!screen.d.canConfirm; onTapped: app.drawerConfirm() }
    }
}
