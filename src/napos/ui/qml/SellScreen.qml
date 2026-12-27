import QtQuick

Item {
    id: sell
    property var v: app.view
    property var w: app.weighing  // follows the scale without redrawing the rest
    property bool searchReady: !v.weigh.name && !v.discount.mode && !v.custom.open && !v.parkedOpen && !v.lock.title && !v.naming.title && !v.drawer.kind && v.ask === "" && !v.notice.title
    onSearchReadyChanged: {
        if (searchReady) searchInput.forceActiveFocus()
    }
    Component.onCompleted: {
        if (searchReady) searchInput.forceActiveFocus()
    }
    Connections {
        target: app
        function onChanged() {
            if (!app || !app.view) return
            if (searchInput.text !== app.view.search) {
                searchInput.text = app.view.search || ""
            }
            if (sell.searchReady && !searchInput.activeFocus) {
                searchInput.forceActiveFocus()
            }
        }
    }
    Header { title: v.shop + "  \u00b7  " + v.clerk; bannerCenter: 452; bannerRight: 584 }
    Btn { x: 592; y: 4; width: 112; height: 48; size: 17; primary: v.parkedOpen; text: v.parkedCount > 0 ? "Parked (" + v.parkedCount + ")" : "Parked"; onTapped: app.toggleParked() }
    Btn { x: 712; y: 4; width: 84; height: 48; size: 17; text: "Drawer"; onTapped: app.openDrawer("no_sale") }
    Btn { x: 804; y: 4; width: 116; height: 48; size: 17; text: "Switch clerk"; onTapped: app.go("start") }
    Btn { x: 928; y: 4; width: 88; height: 48; size: 17; text: "Admin"; onTapped: app.go("admin") }

    Column {
        x: 8
        y: 64
        spacing: 8
        visible: !v.weigh.name && !v.discount.mode && !v.custom.open && !v.parkedOpen
        Row {
            spacing: 8
            Rectangle {
                width: 408; height: 56; radius: 8; color: "white"
                border.color: searchInput.activeFocus ? "#1f3b57" : "#8b949e"
                border.width: searchInput.activeFocus ? 2 : 1
                Label {
                    x: 16
                    anchors.verticalCenter: parent.verticalCenter
                    color: "#5b6670"
                    visible: searchInput.text === ""
                    text: "Search or scan"
                }
                TextInput {
                    id: searchInput
                    x: 16
                    y: 0
                    width: v.search ? 336 : 376
                    height: 56
                    verticalAlignment: TextInput.AlignVCenter
                    font.pixelSize: 20
                    color: "#16202a"
                    clip: true
                    enabled: sell.searchReady
                    focus: sell.searchReady
                    text: v.search || ""
                    onTextEdited: app.setSearch(text)
                    Keys.onReturnPressed: app.submitScan(text)
                    Keys.onEnterPressed: app.submitScan(text)
                }
                Btn {
                    x: 356
                    y: 4
                    width: 48
                    height: 48
                    size: 22
                    visible: !!v.search
                    text: "\u00d7"
                    onTapped: {
                        app.clearSearch()
                        if (sell.searchReady) searchInput.forceActiveFocus()
                    }
                }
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
                Btn {
                    width: 113; height: 56; size: 17; text: modelData
                    selected: !v.search && v.category === modelData
                    onTapped: {
                        app.category(modelData)
                    }
                }
            }
            Btn { visible: v.moreCategories !== ""; width: 113; height: 56; size: 17; text: v.moreCategories; onTapped: app.turnCategories(1) }
        }
        Item {
            width: 600
            height: 464
            Grid {
                columns: 4
                spacing: 8
                visible: !v.unknownCode
                Repeater {
                    model: v.tiles
                    Rectangle {
                        width: 144; height: 110; radius: 8
                        color: area.pressed ? "#d5dbe1" : "white"
                        border.color: "#8b949e"
                        Text {
                            textFormat: Text.PlainText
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
                        MouseArea {
                            id: area
                            anchors.fill: parent
                            onClicked: app.tap(modelData.key)
                        }
                    }
                }
            }
            Label {
                anchors.centerIn: parent
                visible: !v.unknownCode && v.tiles.length === 0
                color: "#5b6670"
                font.pixelSize: 22
                text: "No matching products"
            }
            Rectangle {
                anchors.centerIn: parent
                width: 560
                height: 220
                radius: 10
                color: "white"
                border.color: "#1f3b57"
                border.width: 2
                visible: !!v.unknownCode
                Column {
                    anchors.fill: parent
                    anchors.margins: 20
                    spacing: 16
                    Label {
                        width: 520
                        font.pixelSize: 24
                        font.bold: true
                        elide: Text.ElideRight
                        text: "Unknown code: " + (v.unknownCode || "")
                    }
                    Label {
                        width: 520
                        wrapMode: Text.WordWrap
                        color: "#4a545e"
                        text: "No product matches this barcode or lookup code. Add it in Admin or dismiss to continue selling."
                    }
                    Row {
                        spacing: 12
                        Btn {
                            width: 254
                            height: 64
                            primary: true
                            text: "Add product"
                            onTapped: app.addUnknownProduct()
                        }
                        Btn {
                            width: 254
                            height: 64
                            text: "Dismiss"
                            onTapped: app.dismissUnknownCode()
                        }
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
                        id: held
                        property bool confirming: modelData.confirming
                        width: 600
                        height: 126
                        radius: 8
                        color: "white"
                        border.color: modelData.earlier ? "#a3261b" : "#c3cad1"
                        Label { x: 12; y: 2; width: 560 - heldTotal.width; font.pixelSize: 19; font.bold: true; text: modelData.label }
                        Label { id: heldTotal; anchors.right: parent.right; anchors.rightMargin: 12; y: 2; font.pixelSize: 20; font.bold: true; text: modelData.total }
                        Label { x: 12; y: 25; width: 576; font.pixelSize: 14; color: modelData.earlier ? "#a3261b" : "#4a545e"; text: modelData.meta }
                        Label { x: 12; y: 41; width: 576 - heldWarnings.width - 12; font.pixelSize: 14; color: "#4a545e"; text: modelData.discounts }
                        Label { id: heldWarnings; anchors.right: parent.right; anchors.rightMargin: 12; y: 41; font.pixelSize: 14; font.bold: true; color: "#a3261b"; text: modelData.warnings }
                        Row {
                            visible: !held.confirming
                            x: 12
                            y: 59
                            spacing: 8
                            Btn { width: 240; height: 64; primary: true; text: "Resume"; enabled: !v.frozen; onTapped: app.resumeParked(modelData.id) }
                            Btn { width: 152; height: 64; text: "Note"; onTapped: app.editParkedNote(modelData.id) }
                            Btn { width: 168; height: 64; danger: true; text: "Discard"; onTapped: app.askDiscardParked(modelData.id) }
                        }
                        // Keep it takes the place of Discard, so a double tap discards nothing.
                        Row {
                            visible: held.confirming
                            x: 12
                            y: 59
                            spacing: 8
                            Label { width: 240; height: 64; verticalAlignment: Text.AlignVCenter; font.bold: true; text: "Discard this basket?" }
                            Btn { width: 152; height: 64; danger: true; text: "Discard it"; onTapped: app.confirmDiscardParked(modelData.id) }
                            Btn { width: 168; height: 64; text: "Keep it"; onTapped: app.cancelDiscardParked() }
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
        visible: !!v.notice.title
        color: "#99000000"
        MouseArea { anchors.fill: parent }
        Rectangle {
            anchors.centerIn: parent
            width: 720
            // One height for every page, so that Next stays where it is.
            height: 164 + (v.notice.pages > 1 ? 376 : noticeLines.height)
            radius: 12
            color: "white"
            Label { x: 24; y: 16; width: 672; font.pixelSize: 24; font.bold: true; text: v.notice.title || "" }
            Column {
                id: noticeLines
                x: 24
                y: 56
                spacing: 8
                Repeater {
                    model: v.notice.lines || []
                    Label { width: 672; wrapMode: Text.WordWrap; maximumLineCount: 2; text: modelData }
                }
            }
            Row {
                x: 24
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 104
                spacing: 8
                visible: v.notice.pages > 1
                Btn { width: 216; text: "Previous"; enabled: v.notice.page > 0; onTapped: app.turnNotice(-1) }
                Label { width: 224; height: 56; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; text: "Page " + (v.notice.page + 1) + " of " + v.notice.pages }
                Btn { width: 216; text: "Next"; enabled: v.notice.page + 1 < v.notice.pages; onTapped: app.turnNotice(1) }
            }
            Btn { x: 24; anchors.bottom: parent.bottom; anchors.bottomMargin: 16; width: 328; height: 72; text: "Hold it again"; onTapped: app.answerNotice(false) }
            Btn { x: 368; anchors.bottom: parent.bottom; anchors.bottomMargin: 16; width: 328; height: 72; primary: true; text: v.notice.action || ""; onTapped: app.answerNotice(true) }
        }
    }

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
