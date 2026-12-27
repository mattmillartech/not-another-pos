import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop + "  \u00b7  " + v.clerk }
    Btn { x: 896; y: 4; width: 120; height: 48; text: "Admin"; onTapped: app.go("admin") }
    Btn { x: 752; y: 4; width: 136; height: 48; text: "Refund"; enabled: !v.saves; onTapped: app.go("refund") }

    Column {
        x: 8
        y: 64
        spacing: 8
        visible: !v.weigh.name
        Rectangle {
            width: 600; height: 56; radius: 8; color: "white"; border.color: "#8b949e"
            Label { x: 16; anchors.verticalCenter: parent.verticalCenter; color: "#5b6670"; text: "Search or scan" }
        }
        Row {
            spacing: 8
            Repeater {
                model: v.categories
                Btn { width: 113; height: 56; size: 17; text: modelData; selected: v.category === modelData; onTapped: app.category(modelData) }
            }
        }
        Item {
            width: 600
            height: 464
            Grid {
                columns: 4
                spacing: 8
                Repeater {
                    model: v.tiles
                    Rectangle {
                        width: 144; height: 110; radius: 8
                        color: area.pressed ? "#d5dbe1" : "white"
                        border.color: "#8b949e"
                        Text {
                            x: 6; y: 6; width: 132; height: 54
                            text: modelData.name
                            font.pixelSize: 18
                            font.bold: true
                            color: "#16202a"
                            wrapMode: Text.WordWrap
                            maximumLineCount: 2
                            elide: Text.ElideRight
                            horizontalAlignment: Text.AlignHCenter
                        }
                        Label { y: 62; width: 144; horizontalAlignment: Text.AlignHCenter; text: modelData.price }
                        Label { y: 86; width: 144; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 16; color: modelData.left === "0 left" ? "#a3261b" : "#4a545e"; text: modelData.left }
                        MouseArea { id: area; anchors.fill: parent; onClicked: app.tap(modelData.key) }
                    }
                }
            }
        }
        Row {
            spacing: 8
            Btn { width: 196; text: "Previous"; enabled: v.page > 0; onTapped: app.turnPage(-1) }
            Label { width: 192; height: 56; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; text: "Page " + (v.page + 1) + " of " + v.pages }
            Btn { width: 196; text: "Next"; enabled: v.page + 1 < v.pages; onTapped: app.turnPage(1) }
        }
        Label { width: 600; height: 32; color: "#a3261b"; font.bold: true; text: v.message }
    }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!v.weigh.name
        Label { width: 600; font.pixelSize: 28; font.bold: true; text: v.weigh.name || "" }
        Label { y: 40; text: v.weigh.price || "" }
        Label { y: 84; text: v.weigh.help || "" }
        Label { y: 120; font.pixelSize: 48; text: (v.entry || "0") + " " + (v.weigh.unit || "") }
        Label { x: 340; y: 132; font.pixelSize: 36; text: v.weigh.total || "" }
        Keypad { x: 0; y: 200 }
        Btn { y: 536; width: 160; height: 72; text: "Cancel"; onTapped: app.cancelEntry() }
        Btn { x: 168; y: 536; width: 160; height: 72; primary: true; text: v.weigh.action || "Add"; enabled: !!v.weigh.valid; onTapped: app.acceptEntry() }
    }

    Cart { x: 616; y: 64 }

    Rectangle {
        anchors.fill: parent
        visible: v.ask !== ""
        color: "#99000000"
        MouseArea { anchors.fill: parent }
        Rectangle {
            anchors.centerIn: parent
            width: 520
            height: 240
            radius: 12
            color: "white"
            Label {
                x: 24
                y: 24
                width: 472
                wrapMode: Text.WordWrap
                maximumLineCount: 3
                font.pixelSize: 24
                text: "The count says there is not enough " + v.ask + "."
            }
            Btn { x: 24; y: 144; width: 228; height: 72; text: "Don't add it"; onTapped: app.answer(false) }
            Btn { x: 268; y: 144; width: 228; height: 72; primary: true; text: "Sell anyway"; onTapped: app.answer(true) }
        }
    }
}
