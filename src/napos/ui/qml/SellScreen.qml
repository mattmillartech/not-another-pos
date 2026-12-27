import QtQuick

Item {
    property var v: app.view
    property var w: app.weighing  // follows the scale without redrawing the rest
    Header { title: v.shop + "  \u00b7  " + v.clerk }
    Btn { x: 656; y: 4; width: 92; height: 48; text: "Drawer"; onTapped: app.openDrawer("no_sale") }
    Btn { x: 756; y: 4; width: 132; height: 48; text: "Switch clerk"; onTapped: app.go("start") }
    Btn { x: 896; y: 4; width: 120; height: 48; text: "Admin"; onTapped: app.go("admin") }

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
        visible: !!w.name

        // Piece quantity replacement panel
        Item {
            anchors.fill: parent
            visible: !w.weighed
            Label { width: 600; font.pixelSize: 28; font.bold: true; text: w.name || "" }
            Label { y: 40; text: w.price || "" }
            Label { y: 84; text: w.help || "" }
            Label { y: 120; font.pixelSize: 48; text: (v.entry || "0") + " " + (w.unit || "") }
            Label { x: 340; y: 132; font.pixelSize: 36; text: w.total || "" }
            Keypad { x: 0; y: 200 }
            Btn { y: 536; width: 160; height: 72; text: "Cancel"; onTapped: app.cancelEntry() }
            Btn { x: 168; y: 536; width: 160; height: 72; primary: true; text: w.action || "Add"; enabled: !!w.valid; onTapped: app.acceptEntry() }
            Label { x: 340; y: 212; width: 252; wrapMode: Text.WordWrap; color: "#4a545e"; visible: !!w.discount; text: "Line discount: " + (w.discount || "") }
            Btn { x: 340; y: 536; width: 252; height: 72; visible: !!w.replacing; text: "Discount item"; onTapped: app.openLineDiscount() }
        }

        // Weighed product panel (live scale + manual gross + preset/live/manual tare)
        Item {
            anchors.fill: parent
            visible: !!w.weighed
            Label { width: 420; elide: Text.ElideRight; font.pixelSize: 26; font.bold: true; text: w.name || "" }
            Label { x: 428; y: 6; width: 172; horizontalAlignment: Text.AlignRight; color: "#4a545e"; text: w.price || "" }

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
                    Label { font.pixelSize: 22; font.bold: true; text: w.grossText || "" }
                }
                Column {
                    x: 156; y: 10; width: 176; spacing: 4
                    Label { font.pixelSize: 15; color: "#4a545e"; text: "Tare (" + (w.tareSource || "None") + ")" }
                    Label { font.pixelSize: 22; font.bold: true; text: w.tareText || "" }
                }
                Column {
                    x: 336; y: 10; width: 132; spacing: 4
                    Label { font.pixelSize: 15; color: "#4a545e"; text: "Net" }
                    Label { font.pixelSize: 24; font.bold: true; text: w.netText || "" }
                }
                Column {
                    x: 472; y: 10; width: 116; spacing: 4
                    Label { width: 116; horizontalAlignment: Text.AlignRight; font.pixelSize: 15; color: "#4a545e"; text: "Total" }
                    Label { width: 116; horizontalAlignment: Text.AlignRight; font.pixelSize: 24; font.bold: true; text: w.total || "" }
                }
            }

            Row {
                y: 128
                spacing: 8
                Btn {
                    visible: !!w.scaleConnected
                    width: 112; height: 52; size: 18
                    text: "Tare"
                    enabled: !!w.canTare
                    onTapped: app.captureTare()
                }
                Btn {
                    width: w.scaleConnected ? 136 : 192; height: 52; size: 18
                    selected: !!w.enteringTare
                    text: "Type tare"
                    onTapped: app.startTypeTare()
                }
                Btn {
                    width: w.scaleConnected ? 136 : 192; height: 52; size: 18
                    text: "Clear tare"
                    enabled: !!w.hasTare
                    onTapped: app.clearTare()
                }
                Btn {
                    visible: !!w.scaleConnected
                    width: 192; height: 52; size: 18
                    text: w.mode === "scale" ? "Type weight" : "Use scale"
                    onTapped: w.mode === "scale" ? app.useManualWeight() : app.useScaleWeight()
                }
            }

            Label { y: 188; width: 600; font.pixelSize: 16; color: "#4a545e"; text: w.help || "" }
            Btn { y: 648; width: 328; height: 48; visible: !!w.replacing; text: "Discount item"; onTapped: app.openLineDiscount() }
            Label { x: 340; y: 661; width: 260; color: "#4a545e"; visible: !!w.discount; text: "Line discount: " + (w.discount || "") }

            // Live scale mode
            Item {
                y: 220
                width: 600
                height: 460
                visible: w.mode === "scale" && !w.enteringTare
                Rectangle {
                    width: 600; height: 156; radius: 8; color: "white"; border.color: "#8b949e"
                    Label { x: 16; y: 16; font.pixelSize: 16; color: "#4a545e"; text: "Net weight (live scale)" }
                    Label { x: 16; y: 44; font.pixelSize: 48; font.bold: true; text: w.netText || "" }
                    Label { x: 16; y: 112; width: 568; font.pixelSize: 16; color: "#4a545e"; text: "Gross " + (w.grossText || "") + "  \u2212  Tare " + (w.tareText || "") + " (" + (w.tareSource || "None") + ")" }
                    Label { anchors.right: parent.right; anchors.rightMargin: 16; y: 48; font.pixelSize: 36; font.bold: true; text: w.total || "" }
                }
                Btn { y: 172; width: 148; height: 72; text: "Cancel"; onTapped: app.cancelEntry() }
                Btn { x: 156; y: 172; width: 220; height: 72; primary: true; text: w.action || "Add"; enabled: !!w.valid; onTapped: app.acceptEntry() }
                Label { x: 388; y: 172; width: 212; height: 72; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: w.blocked || v.message }
            }

            // Manual weight or manual tare keypad
            Item {
                y: 220
                width: 600
                height: 460
                visible: w.mode === "manual" || !!w.enteringTare
                Label { font.pixelSize: 38; font.bold: true; text: (w.enteringTare ? "Tare: " : "Gross: ") + (v.entry || "0") + " " + (w.unit || "") }
                Keypad { x: 0; y: 56; keyHeight: 64 }
                Btn {
                    y: 348; width: 160; height: 72
                    text: "Cancel"
                    onTapped: w.enteringTare ? app.cancelTare() : app.cancelEntry()
                }
                Btn {
                    x: 168; y: 348; width: 196; height: 72; primary: true
                    text: w.enteringTare ? "Set tare" : (w.action || "Add")
                    enabled: w.enteringTare ? !!w.tareEntryValid : !!w.valid
                    onTapped: w.enteringTare ? app.acceptTare() : app.acceptEntry()
                }
                Label {
                    x: 376; y: 348; width: 224; height: 72
                    verticalAlignment: Text.AlignVCenter
                    wrapMode: Text.WordWrap
                    color: "#a3261b"
                    font.bold: true
                    text: w.enteringTare ? v.message : (w.blocked || v.message)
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
