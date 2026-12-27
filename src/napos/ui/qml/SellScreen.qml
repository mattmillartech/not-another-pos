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

        // Piece quantity replacement panel
        Item {
            anchors.fill: parent
            visible: !v.weigh.weighed
            Label { width: 600; font.pixelSize: 28; font.bold: true; text: v.weigh.name || "" }
            Label { y: 40; text: v.weigh.price || "" }
            Label { y: 84; text: v.weigh.help || "" }
            Label { y: 120; font.pixelSize: 48; text: (v.entry || "0") + " " + (v.weigh.unit || "") }
            Label { x: 340; y: 132; font.pixelSize: 36; text: v.weigh.total || "" }
            Keypad { x: 0; y: 200 }
            Btn { y: 536; width: 160; height: 72; text: "Cancel"; onTapped: app.cancelEntry() }
            Btn { x: 168; y: 536; width: 160; height: 72; primary: true; text: v.weigh.action || "Add"; enabled: !!v.weigh.valid; onTapped: app.acceptEntry() }
            Label { x: 340; y: 212; width: 252; wrapMode: Text.WordWrap; color: "#4a545e"; visible: !!v.weigh.discount; text: "Line discount: " + (v.weigh.discount || "") }
            Btn { x: 340; y: 536; width: 252; height: 72; visible: !!v.weigh.replacing; text: "Discount item"; onTapped: app.openLineDiscount() }
        }

        // Weighed product panel (live scale + manual gross + preset/live/manual tare)
        Item {
            anchors.fill: parent
            visible: !!v.weigh.weighed
            Label { width: 420; elide: Text.ElideRight; font.pixelSize: 26; font.bold: true; text: v.weigh.name || "" }
            Label { x: 428; y: 6; width: 172; horizontalAlignment: Text.AlignRight; color: "#4a545e"; text: v.weigh.price || "" }

            Rectangle {
                y: 38
                width: 600
                height: 82
                radius: 8
                color: "white"
                border.color: "#c3cad1"
                Column {
                    x: 12; y: 10; width: 140; spacing: 4
                    Label { font.pixelSize: 15; color: "#4a545e"; text: "Gross" }
                    Label { font.pixelSize: 22; font.bold: true; text: v.weigh.grossText || "" }
                }
                Column {
                    x: 156; y: 10; width: 176; spacing: 4
                    Label { font.pixelSize: 15; color: "#4a545e"; text: "Tare (" + (v.weigh.tareSource || "None") + ")" }
                    Label { font.pixelSize: 22; font.bold: true; text: v.weigh.tareText || "" }
                }
                Column {
                    x: 336; y: 10; width: 132; spacing: 4
                    Label { font.pixelSize: 15; color: "#4a545e"; text: "Net" }
                    Label { font.pixelSize: 24; font.bold: true; text: v.weigh.netText || "" }
                }
                Column {
                    x: 472; y: 10; width: 116; spacing: 4
                    Label { width: 116; horizontalAlignment: Text.AlignRight; font.pixelSize: 15; color: "#4a545e"; text: "Total" }
                    Label { width: 116; horizontalAlignment: Text.AlignRight; font.pixelSize: 24; font.bold: true; text: v.weigh.total || "" }
                }
            }

            Row {
                y: 128
                spacing: 8
                Btn {
                    visible: !!v.weigh.scaleConnected
                    width: 112; height: 52; size: 18
                    text: "Tare"
                    enabled: !!v.weigh.canTare
                    onTapped: app.captureTare()
                }
                Btn {
                    width: v.weigh.scaleConnected ? 136 : 192; height: 52; size: 18
                    selected: !!v.weigh.enteringTare
                    text: "Type tare"
                    onTapped: app.startTypeTare()
                }
                Btn {
                    width: v.weigh.scaleConnected ? 136 : 192; height: 52; size: 18
                    text: "Clear tare"
                    enabled: !!v.weigh.hasTare
                    onTapped: app.clearTare()
                }
                Btn {
                    visible: !!v.weigh.scaleConnected
                    width: 192; height: 52; size: 18
                    text: v.weigh.mode === "scale" ? "Type weight" : "Use scale"
                    onTapped: v.weigh.mode === "scale" ? app.useManualWeight() : app.useScaleWeight()
                }
            }

            Label { y: 188; width: 600; font.pixelSize: 16; color: "#4a545e"; text: v.weigh.help || "" }
            Btn { y: 648; width: 328; height: 48; visible: !!v.weigh.replacing; text: "Discount item"; onTapped: app.openLineDiscount() }
            Label { x: 340; y: 661; width: 260; color: "#4a545e"; visible: !!v.weigh.discount; text: "Line discount: " + (v.weigh.discount || "") }

            // Live scale mode
            Item {
                y: 220
                width: 600
                height: 460
                visible: v.weigh.mode === "scale" && !v.weigh.enteringTare
                Rectangle {
                    width: 600; height: 156; radius: 8; color: "white"; border.color: "#8b949e"
                    Label { x: 16; y: 16; font.pixelSize: 16; color: "#4a545e"; text: "Net weight (live scale)" }
                    Label { x: 16; y: 44; font.pixelSize: 48; font.bold: true; text: v.weigh.netText || "" }
                    Label { x: 16; y: 112; width: 568; font.pixelSize: 16; color: "#4a545e"; text: "Gross " + (v.weigh.grossText || "") + "  \u2212  Tare " + (v.weigh.tareText || "") + " (" + (v.weigh.tareSource || "None") + ")" }
                    Label { anchors.right: parent.right; anchors.rightMargin: 16; y: 48; font.pixelSize: 36; font.bold: true; text: v.weigh.total || "" }
                }
                Btn { y: 172; width: 148; height: 72; text: "Cancel"; onTapped: app.cancelEntry() }
                Btn { x: 156; y: 172; width: 220; height: 72; primary: true; text: v.weigh.action || "Add"; enabled: !!v.weigh.valid; onTapped: app.acceptEntry() }
                Label { x: 388; y: 172; width: 212; height: 72; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.weigh.blocked || v.message }
            }

            // Manual weight or manual tare keypad
            Item {
                y: 220
                width: 600
                height: 460
                visible: v.weigh.mode === "manual" || !!v.weigh.enteringTare
                Label { font.pixelSize: 38; font.bold: true; text: (v.weigh.enteringTare ? "Tare: " : "Gross: ") + (v.entry || "0") + " " + (v.weigh.unit || "") }
                Keypad { x: 0; y: 56; keyHeight: 64 }
                Btn {
                    y: 348; width: 160; height: 72
                    text: "Cancel"
                    onTapped: v.weigh.enteringTare ? app.cancelTare() : app.cancelEntry()
                }
                Btn {
                    x: 168; y: 348; width: 196; height: 72; primary: true
                    text: v.weigh.enteringTare ? "Set tare" : (v.weigh.action || "Add")
                    enabled: v.weigh.enteringTare ? !!v.weigh.tareEntryValid : !!v.weigh.valid
                    onTapped: v.weigh.enteringTare ? app.acceptTare() : app.acceptEntry()
                }
                Label {
                    x: 376; y: 348; width: 224; height: 72
                    verticalAlignment: Text.AlignVCenter
                    wrapMode: Text.WordWrap
                    color: "#a3261b"
                    font.bold: true
                    text: v.weigh.enteringTare ? v.message : (v.weigh.blocked || v.message)
                }
            }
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
