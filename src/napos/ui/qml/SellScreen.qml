import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop + "  \u00b7  " + v.clerk }
    Btn { x: 896; y: 4; width: 120; height: 48; text: "Admin"; onTapped: app.go("admin") }
    Btn { x: 712; y: 4; width: 176; height: 48; text: "Switch clerk"; onTapped: app.go("start") }

    Column {
        x: 8
        y: 64
        spacing: 8
        visible: !v.weigh.name && !v.discount.mode && !v.custom.open
        Row {
            spacing: 8
            Rectangle {
                width: 408; height: 56; radius: 8; color: "white"; border.color: "#8b949e"
                Label { x: 16; anchors.verticalCenter: parent.verticalCenter; color: "#5b6670"; text: "Search or scan" }
            }
            Btn {
                width: 184
                height: 48
                anchors.verticalCenter: parent.verticalCenter
                text: "Custom amount"
                enabled: !v.frozen
                onTapped: app.openCustomAmount()
            }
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
        Label { width: 600; font.pixelSize: 28; font.bold: true; text: off.d.title || "" }
        Label { y: 40; width: 600; color: "#4a545e"; text: off.d.current ? "Now " + off.d.current : (off.d.hint || "") }
        Row {
            y: 80
            spacing: 8
            visible: off.d.mode === "admin" && !off.d.line
            Btn { width: 160; selected: !off.d.byAmount; text: "Percent"; onTapped: app.discountByAmount(false) }
            Btn { width: 160; selected: !!off.d.byAmount; text: "Amount"; onTapped: app.discountByAmount(true) }
        }
        Row {
            y: 80
            spacing: 8
            visible: off.d.mode === "admin" && !!off.d.line
            Btn { width: 192; selected: off.d.kind === "percent"; text: "Percent off"; onTapped: app.discountKind("percent") }
            Btn { width: 192; selected: off.d.kind === "amount"; text: "Amount off"; onTapped: app.discountKind("amount") }
            Btn { width: 192; selected: off.d.kind === "override"; text: "Set price"; onTapped: app.discountKind("override") }
        }
        Label {
            y: 144
            font.pixelSize: 48
            text: off.d.mode !== "admin"
                ? (v.entry || "-")
                : off.d.kind === "override"
                    ? "$" + (v.entry || "0") + (off.d.unit || "")
                    : off.d.byAmount
                        ? "$" + (v.entry || "0")
                        : (v.entry || "0") + "%"
        }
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
        Label { x: 340; y: 212; width: 252; wrapMode: Text.WordWrap; color: "#4a545e"; visible: !!v.weigh.discount; text: "Line discount: " + (v.weigh.discount || "") }
        Btn { y: 536; width: 160; height: 72; text: "Cancel"; onTapped: app.cancelEntry() }
        Btn { x: 168; y: 536; width: 160; height: 72; primary: true; text: v.weigh.action || "Add"; enabled: !!v.weigh.valid; onTapped: app.acceptEntry() }
        Btn { x: 340; y: 536; width: 252; height: 72; visible: !!v.weigh.replacing; text: "Discount item"; onTapped: app.openLineDiscount() }
    }

    Item {
        id: customPanel
        property var c: v.custom
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!c.open
        Label { width: 600; font.pixelSize: 28; font.bold: true; text: "Custom amount" }
        Row {
            y: 44
            spacing: 8
            Rectangle {
                width: 424; height: 48; radius: 8; color: "white"; border.color: "#8b949e"
                Label {
                    x: 16; width: 392; anchors.verticalCenter: parent.verticalCenter
                    color: customPanel.c.hasLabel ? "#16202a" : "#5b6670"
                    text: customPanel.c.label || "Custom amount"
                }
            }
            Btn { width: 168; height: 48; text: "Label"; onTapped: app.editCustomLabel() }
        }
        Label { y: 108; width: 336; font.pixelSize: 48; text: "$" + (v.entry || "0") }
        Label { x: 344; y: 120; width: 256; font.pixelSize: 36; visible: !!customPanel.c.showTotal; text: customPanel.c.total || "" }
        Label { x: 344; y: 112; width: 256; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: customPanel.c.problem || "" }
        Keypad { x: 0; y: 184 }
        Btn {
            x: 344; y: 184; width: 256; height: 72
            visible: !!customPanel.c.taxEnabled
            selected: !!customPanel.c.taxOn
            text: customPanel.c.taxText || "Tax"
            onTapped: app.toggleCustomTax()
        }
        Label {
            x: 344; y: 268; width: 256; wrapMode: Text.WordWrap; color: "#4a545e"
            visible: !!customPanel.c.taxEnabled
            text: customPanel.c.taxNote || ""
        }
        Row {
            y: 520
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: app.cancelCustomAmount() }
            Btn { width: 240; height: 72; primary: true; text: customPanel.c.action || "Add"; enabled: !!customPanel.c.valid; onTapped: app.acceptCustomAmount() }
        }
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
