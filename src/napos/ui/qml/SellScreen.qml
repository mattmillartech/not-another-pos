import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop + "  \u00b7  " + v.clerk; bannerCenter: 452 }
    Btn { x: 644; y: 4; width: 112; height: 48; size: 17; primary: v.parkedOpen; text: v.parkedCount > 0 ? "Parked (" + v.parkedCount + ")" : "Parked"; onTapped: app.toggleParked() }
    Btn { x: 764; y: 4; width: 124; height: 48; size: 17; text: "Switch clerk"; onTapped: app.go("start") }
    Btn { x: 896; y: 4; width: 120; height: 48; text: "Admin"; onTapped: app.go("admin") }

    Column {
        x: 8
        y: 64
        spacing: 8
        visible: !v.weigh.name && !v.discount.mode && !v.parkedOpen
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
        id: off
        property var d: v.discount
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!d.mode
        Label { width: 600; font.pixelSize: 28; font.bold: true; text: off.d.mode === "admin" ? "Discount on this sale" : "Discount code" }
        Label { y: 40; width: 600; color: "#4a545e"; text: off.d.current ? "Now " + off.d.current : (off.d.hint || "") }
        Row {
            y: 80
            spacing: 8
            visible: off.d.mode === "admin"
            Btn { width: 160; selected: !off.d.byAmount; text: "Percent"; onTapped: app.discountByAmount(false) }
            Btn { width: 160; selected: !!off.d.byAmount; text: "Amount"; onTapped: app.discountByAmount(true) }
        }
        Label { y: 144; font.pixelSize: 48; text: off.d.mode !== "admin" ? (v.entry || "-") : off.d.byAmount ? "$" + (v.entry || "0") : (v.entry || "0") + "%" }
        Keypad { y: 224 }
        Label { x: 340; y: 236; width: 250; wrapMode: Text.WordWrap; font.pixelSize: 24; text: off.d.preview || "" }
        Row {
            y: 560
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: app.closeDiscount() }
            Btn { width: 160; height: 72; primary: true; text: "Apply"; enabled: off.d.mode === "admin" ? !!off.d.preview : v.entry !== ""; onTapped: off.d.mode === "admin" ? app.applyDiscount() : app.applyCode() }
            Btn { width: 160; height: 72; visible: off.d.mode === "code"; text: "Admin"; onTapped: app.adminDiscount() }
        }
        Btn { y: 640; width: 328; height: 48; visible: !!off.d.current; danger: true; text: "Remove the discount"; onTapped: app.removeDiscount() }
        Label { x: 340; y: 640; width: 260; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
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

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: v.parkedOpen
        Label { y: 10; width: 460; font.pixelSize: 28; font.bold: true; text: "Parked baskets" }
        Btn { x: 472; y: 0; width: 128; height: 56; text: "Back"; onTapped: app.closeParked() }
        Item {
            y: 64
            width: 600
            height: 528
            Label {
                visible: v.parkedCount === 0
                anchors.centerIn: parent
                color: "#5b6670"
                font.pixelSize: 22
                text: "No parked baskets"
            }
            Column {
                spacing: 8
                Repeater {
                    model: v.parked
                    Rectangle {
                        width: 600
                        height: 126
                        radius: 8
                        color: "white"
                        border.color: "#c3cad1"
                        Label {
                            x: 12
                            y: 6
                            width: 440
                            font.pixelSize: 20
                            font.bold: true
                            elide: Text.ElideRight
                            text: modelData.label
                        }
                        Label {
                            anchors.right: parent.right
                            anchors.rightMargin: 12
                            y: 6
                            font.pixelSize: 22
                            font.bold: true
                            text: modelData.total
                        }
                        Label {
                            x: 12
                            y: 32
                            width: 576
                            font.pixelSize: 15
                            elide: Text.ElideRight
                            color: modelData.removed ? "#a3261b" : "#4a545e"
                            text: modelData.meta
                        }
                        Row {
                            visible: !modelData.confirming
                            x: 12
                            y: 56
                            spacing: 8
                            Btn { width: 240; height: 64; primary: true; text: "Resume"; enabled: !v.frozen; onTapped: app.resumeParked(modelData.id) }
                            Btn { width: 152; height: 64; text: "Note"; onTapped: app.editParkedNote(modelData.id) }
                            Btn { width: 168; height: 64; danger: true; text: "Discard"; onTapped: app.askDiscardParked(modelData.id) }
                        }
                        Row {
                            visible: !!modelData.confirming
                            x: 12
                            y: 56
                            spacing: 8
                            Btn { width: 284; height: 64; text: "Keep"; onTapped: app.cancelDiscardParked() }
                            Btn { width: 284; height: 64; danger: true; text: "Confirm discard"; onTapped: app.confirmDiscardParked(modelData.id) }
                        }
                    }
                }
            }
        }
        Row {
            y: 600
            spacing: 8
            Btn { width: 196; text: "Previous"; enabled: v.parkedPage > 0; onTapped: app.turnParked(-1) }
            Label { width: 192; height: 56; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; text: "Page " + (v.parkedPage + 1) + " of " + v.parkedPages }
            Btn { width: 196; text: "Next"; enabled: v.parkedPage + 1 < v.parkedPages; onTapped: app.turnParked(1) }
        }
        Label { y: 664; width: 600; height: 32; color: "#a3261b"; font.bold: true; text: v.message }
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
