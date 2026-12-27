pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var w: screen.app.weighing  // follows the scale without redrawing the rest
    Header { app: screen.app; title: screen.v.shop + "  \u00b7  " + screen.v.clerk; bannerCenter: 452; bannerRight: 584 }
    Btn { x: 592; y: 4; width: 112; height: 48; size: 17; primary: screen.v.parkedOpen; text: screen.v.parkedCount > 0 ? "Parked (" + screen.v.parkedCount + ")" : "Parked"; onTapped: screen.app.toggleParked() }
    Btn { x: 712; y: 4; width: 84; height: 48; size: 17; text: "Drawer"; onTapped: screen.app.openDrawer("no_sale") }
    Btn { x: 804; y: 4; width: 116; height: 48; size: 17; text: "Switch clerk"; onTapped: screen.app.go("start") }
    Btn { x: 928; y: 4; width: 88; height: 48; size: 17; text: screen.v.agentPending ? "Admin (" + screen.v.agentPending + ")" : "Admin"; onTapped: screen.app.go("admin") }

    Column {
        x: 8
        y: 64
        spacing: 5
        visible: !screen.v.weigh.name && !screen.v.discount.mode && !screen.v.custom.open && !screen.v.parkedOpen
        Row {
            spacing: 8
            Rectangle {
                width: 276; height: 56; radius: 8
                color: screen.v.scannerProblem ? "#fff8eb" : "white"
                border.color: screen.v.scannerProblem ? "#d9822b" : "#8b949e"
                Label {
                    x: 12; width: 252
                    anchors.verticalCenter: parent.verticalCenter
                    wrapMode: screen.v.search ? Text.NoWrap : Text.WordWrap
                    maximumLineCount: 2
                    font.pixelSize: screen.v.scannerProblem ? 15 : 18
                    font.bold: !!screen.v.scannerProblem
                    color: screen.v.scannerProblem ? "#8a4b08" : "#5b6670"
                    text: screen.v.scannerProblem || (screen.v.search ? "Found: " + screen.v.search : "Scan a barcode or tap an item")
                }
            }
            Btn {
                width: 124
                height: 56
                selected: screen.v.search !== ""
                text: screen.v.search ? "Show all" : "Search"
                enabled: !screen.v.frozen || screen.v.search !== ""
                onTapped: screen.v.search ? screen.app.clearSearch() : screen.app.openSearch()
            }
            Btn {
                width: 184
                height: 48
                anchors.verticalCenter: parent.verticalCenter
                text: "Custom amount"
                enabled: !screen.v.frozen
                onTapped: screen.app.openCustomAmount()
            }
        }
        Row {
            spacing: 8
            Repeater {
                model: screen.v.categories
                Btn {
                    required property var modelData
                    width: 113; height: 56; size: 17; text: modelData
                    selected: !screen.v.search && screen.v.category === modelData
                    onTapped: screen.app.category(modelData)
                }
            }
            Btn { visible: screen.v.moreCategories !== ""; width: 113; height: 56; size: 17; text: screen.v.moreCategories; onTapped: screen.app.turnCategories(1) }
        }
        Item {
            z: 1
            width: 600
            height: 464
            Grid {
                columns: 4
                spacing: 8
                visible: !screen.v.unknownCode
                Repeater {
                    model: screen.v.tiles
                    Rectangle {
                        id: tile
                        required property var modelData
                        width: 144; height: 110; radius: 8
                        color: area.pressed ? "#d5dbe1" : "white"
                        border.color: "#8b949e"
                        // With a picture the stock sits on its corner, so the picture stays large.
                        Image {
                            x: 4; y: 4; width: 136; height: 60
                            source: tile.modelData.picture || ""
                            fillMode: Image.PreserveAspectFit
                        }
                        Text {
                            textFormat: Text.PlainText
                            x: 6; y: tile.modelData.picture ? 65 : 6
                            width: 132; height: tile.modelData.picture ? 20 : 54
                            text: tile.modelData.name
                            font.pixelSize: tile.modelData.picture ? 15 : 18
                            font.bold: true
                            color: "#16202a"
                            wrapMode: tile.modelData.picture ? Text.NoWrap : Text.WordWrap
                            maximumLineCount: tile.modelData.picture ? 1 : 2
                            elide: Text.ElideRight
                            horizontalAlignment: Text.AlignHCenter
                        }
                        Label {
                            x: 6; y: tile.modelData.picture ? 86 : 62; width: 132
                            horizontalAlignment: Text.AlignHCenter
                            fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12
                            font.pixelSize: tile.modelData.picture ? 16 : 18
                            text: tile.modelData.price
                        }
                        Label { visible: !tile.modelData.picture; y: 86; width: 144; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 16; color: tile.modelData.left === "0 left" ? "#a3261b" : "#4a545e"; text: tile.modelData.left }
                        Rectangle {
                            visible: !!tile.modelData.picture && !!tile.modelData.left
                            x: 140 - width; y: 4; width: corner.implicitWidth + 8; height: 18; radius: 4
                            color: "white"
                            border.color: "#8b949e"
                            Label { id: corner; anchors.centerIn: parent; font.pixelSize: 13; color: tile.modelData.left === "0 left" ? "#a3261b" : "#4a545e"; text: tile.modelData.left || "" }
                        }
                        MouseArea { id: area; anchors.fill: parent; onClicked: screen.app.tap(tile.modelData.key) }
                    }
                }
            }
            Label {
                anchors.centerIn: parent
                visible: !screen.v.unknownCode && screen.v.tiles.length === 0
                color: "#5b6670"
                font.pixelSize: 22
                text: "No matching products"
            }
            Rectangle {  // its buttons lie on the paging row, so a second tap on Dismiss sells nothing
                y: 300
                width: 600
                height: 228
                radius: 10
                color: "white"
                border.color: "#1f3b57"
                border.width: 2
                visible: !!screen.v.unknownCode
                MouseArea { anchors.fill: parent }
                Label { x: 16; y: 16; width: 568; font.pixelSize: 24; font.bold: true; text: "Unknown code: " + (screen.v.unknownCode || "") }
                Label { x: 16; y: 60; width: 568; wrapMode: Text.WordWrap; color: "#4a545e"; text: "No product has this code. With the admin passcode, add a product or give the code to one that is there. Or dismiss this to go on selling." }
                Btn { x: 8; y: 164; width: 184; height: 56; primary: true; text: "Add product"; onTapped: screen.app.addUnknownProduct() }
                Btn { x: 204; y: 164; width: 184; height: 56; text: "Dismiss"; onTapped: screen.app.dismissUnknownCode() }
                Btn { x: 400; y: 164; width: 184; height: 56; text: "Existing product"; onTapped: screen.app.attachUnknownCode() }
            }
        }
        Pager { page: screen.v.page; pages: screen.v.pages; barHeight: 48; onTurned: function(delta) { screen.app.turnPage(delta) } }
        Message { app: screen.app; width: 600; height: 60; font.pixelSize: 16; maximumLineCount: 3 }
    }

    Item {
        id: off
        property var d: screen.v.discount
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!off.d.mode
        Label { width: 600; font.pixelSize: 28; font.bold: true; text: off.d.title || "" }
        Label { y: 40; width: 600; color: "#4a545e"; text: off.d.mode === "staff" ? (off.d.hint || "") : off.d.current ? "Now " + off.d.current : (off.d.hint || "") }
        DiscountEntry {
            app: screen.app
            y: 80
            enteringValue: off.d.mode === "admin" || off.d.mode === "staff"
            chooseKind: off.d.mode === "admin"
            byAmount: !!off.d.byAmount
            line: !!off.d.line
            kind: off.d.kind || ""
            unit: off.d.unit || ""
            entry: screen.v.entry || ""
        }
        Label { x: 340; y: 236; width: 250; wrapMode: Text.WordWrap; font.pixelSize: 24; text: off.d.preview || "" }
        Row {
            y: 560
            spacing: 8
            Btn { width: 136; height: 72; text: "Cancel"; onTapped: screen.app.closeDiscount() }
            Btn {
                width: 136; height: 72; primary: true; text: "Apply"
                enabled: off.d.mode === "code" ? screen.v.entry !== "" : !!off.d.preview
                onTapped: off.d.mode === "code" ? screen.app.applyCode() : screen.app.applyDiscount()
            }
            Btn { width: 144; height: 72; visible: off.d.mode !== "admin"; text: "Ask admin"; onTapped: screen.app.adminDiscount() }
            Btn { width: 160; height: 72; visible: off.d.mode === "staff"; text: "Use code"; onTapped: screen.app.discountCode() }
        }
        Btn { y: 640; width: 328; height: 48; visible: off.d.mode === "staff" ? !!off.d.removable : !!off.d.current; danger: true; text: "Remove the discount"; onTapped: screen.app.removeDiscount() }
        Label { x: 340; y: 640; width: 260; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!screen.w.name

        // Piece quantity replacement panel
        Item {
            anchors.fill: parent
            visible: !screen.w.weighed
            Label { width: 600; font.pixelSize: 28; font.bold: true; text: screen.w.name || "" }
            Label { y: 40; text: screen.w.price || "" }
            Label { y: 84; text: screen.w.help || "" }
            Label { y: 120; font.pixelSize: 48; text: (screen.v.entry || "0") + " " + (screen.w.unit || "") }
            Label { x: 340; y: 132; font.pixelSize: 36; text: screen.w.total || "" }
            Keypad { app: screen.app; x: 0; y: 200 }
            Btn { y: 536; width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelEntry() }
            Btn { x: 168; y: 536; width: 160; height: 72; primary: true; text: screen.w.action || "Add"; enabled: !!screen.w.valid; onTapped: screen.app.acceptEntry() }
            Label { y: 624; width: 592; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
            Label { x: 340; y: 212; width: 252; wrapMode: Text.WordWrap; color: "#4a545e"; visible: !!screen.w.discount; text: "Line discount: " + (screen.w.discount || "") }
            Btn { x: 340; y: 536; width: 252; height: 72; visible: !!screen.w.replacing; text: "Discount item"; onTapped: screen.app.openLineDiscount() }
        }

        // Weighed product panel (live scale + manual gross + preset/live/manual tare)
        Item {
            anchors.fill: parent
            visible: !!screen.w.weighed
            Label { width: 420; elide: Text.ElideRight; font.pixelSize: 26; font.bold: true; text: screen.w.name || "" }
            Label { x: 428; y: 6; width: 172; horizontalAlignment: Text.AlignRight; color: "#4a545e"; text: screen.w.price || "" }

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
                    Label { font.pixelSize: 22; font.bold: true; text: screen.w.grossText || "" }
                }
                Column {
                    x: 156; y: 10; width: 176; spacing: 4
                    Label { font.pixelSize: 15; color: "#4a545e"; text: "Tare (" + (screen.w.tareSource || "None") + ")" }
                    Label { font.pixelSize: 22; font.bold: true; text: screen.w.tareText || "" }
                }
                Column {
                    x: 336; y: 10; width: 132; spacing: 4
                    Label { font.pixelSize: 15; color: "#4a545e"; text: "Net" }
                    Label { font.pixelSize: 24; font.bold: true; text: screen.w.netText || "" }
                }
                Column {
                    x: 472; y: 10; width: 116; spacing: 4
                    Label { width: 116; horizontalAlignment: Text.AlignRight; font.pixelSize: 15; color: "#4a545e"; text: "Total" }
                    Label { width: 116; horizontalAlignment: Text.AlignRight; font.pixelSize: 24; font.bold: true; text: screen.w.total || "" }
                }
            }

            Row {
                y: 128
                spacing: 8
                Btn {
                    visible: !!screen.w.scaleConnected
                    width: 112; height: 52; size: 18
                    text: "Tare"
                    enabled: !!screen.w.canTare
                    onTapped: screen.app.captureTare()
                }
                Btn {
                    width: screen.w.scaleConnected ? 136 : 192; height: 52; size: 18
                    selected: !!screen.w.enteringTare
                    text: "Type tare"
                    onTapped: screen.app.startTypeTare()
                }
                Btn {
                    width: screen.w.scaleConnected ? 136 : 192; height: 52; size: 18
                    text: "Clear tare"
                    enabled: !!screen.w.hasTare
                    onTapped: screen.app.clearTare()
                }
                Btn {
                    visible: !!screen.w.scaleConnected
                    width: 192; height: 52; size: 18
                    text: screen.w.mode === "scale" ? "Type weight" : "Use scale"
                    onTapped: screen.w.mode === "scale" ? screen.app.useManualWeight() : screen.app.useScaleWeight()
                }
            }

            Label { y: 188; width: 600; font.pixelSize: 16; color: "#4a545e"; text: screen.w.help || "" }
            Btn { y: 648; width: 328; height: 48; visible: !!screen.w.replacing; text: "Discount item"; onTapped: screen.app.openLineDiscount() }
            Label { x: 340; y: 661; width: 260; color: "#4a545e"; visible: !!screen.w.discount; text: "Line discount: " + (screen.w.discount || "") }

            // Live scale mode
            Item {
                y: 220
                width: 600
                height: 460
                visible: screen.w.mode === "scale" && !screen.w.enteringTare
                Rectangle {
                    width: 600; height: 156; radius: 8; color: "white"; border.color: "#8b949e"
                    Label { x: 16; y: 16; font.pixelSize: 16; color: "#4a545e"; text: "Net weight (live scale)" }
                    Label { x: 16; y: 44; font.pixelSize: 48; font.bold: true; text: screen.w.netText || "" }
                    Label { x: 16; y: 112; width: 568; font.pixelSize: 16; color: "#4a545e"; text: "Gross " + (screen.w.grossText || "") + "  \u2212  Tare " + (screen.w.tareText || "") + " (" + (screen.w.tareSource || "None") + ")" }
                    Label { anchors.right: parent.right; anchors.rightMargin: 16; y: 48; font.pixelSize: 36; font.bold: true; text: screen.w.total || "" }
                }
                Btn { y: 172; width: 148; height: 72; text: "Cancel"; onTapped: screen.app.cancelEntry() }
                Btn { x: 156; y: 172; width: 220; height: 72; primary: true; text: screen.w.action || "Add"; enabled: !!screen.w.valid; onTapped: screen.app.acceptEntry() }
                Label { x: 388; y: 172; width: 212; height: 72; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message || screen.w.blocked || "" }
            }

            // Manual weight or manual tare keypad
            Item {
                y: 220
                width: 600
                height: 460
                visible: screen.w.mode === "manual" || !!screen.w.enteringTare
                Label { font.pixelSize: 38; font.bold: true; text: (screen.w.enteringTare ? "Tare: " : "Gross: ") + (screen.v.entry || "0") + " " + (screen.w.unit || "") }
                Keypad { app: screen.app; x: 0; y: 56; keyHeight: 64 }
                Btn {
                    y: 348; width: 160; height: 72
                    text: "Cancel"
                    onTapped: screen.w.enteringTare ? screen.app.cancelTare() : screen.app.cancelEntry()
                }
                Btn {
                    x: 168; y: 348; width: 196; height: 72; primary: true
                    text: screen.w.enteringTare ? "Set tare" : (screen.w.action || "Add")
                    enabled: screen.w.enteringTare ? !!screen.w.tareEntryValid : !!screen.w.valid
                    onTapped: screen.w.enteringTare ? screen.app.acceptTare() : screen.app.acceptEntry()
                }
                Label {
                    x: 376; y: 348; width: 224; height: 72
                    verticalAlignment: Text.AlignVCenter
                    wrapMode: Text.WordWrap
                    color: "#a3261b"
                    font.bold: true
                    text: screen.v.message || (!screen.w.enteringTare && screen.w.blocked) || ""
                }
            }
        }
    }

    Item {
        id: customPanel
        property var c: screen.v.custom
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!customPanel.c.open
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
            Btn { width: 168; height: 48; text: "Label"; onTapped: screen.app.editCustomLabel() }
        }
        Label { y: 108; width: 336; font.pixelSize: 48; text: "$" + (screen.v.entry || "0") }
        Label { x: 344; y: 120; width: 256; font.pixelSize: 36; visible: !!customPanel.c.showTotal; text: customPanel.c.total || "" }
        Label { x: 344; y: 112; width: 256; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: customPanel.c.problem || "" }
        Keypad { app: screen.app; x: 0; y: 184 }
        Btn {
            x: 344; y: 184; width: 256; height: 72
            visible: !!customPanel.c.taxEnabled
            selected: !!customPanel.c.taxOn
            text: customPanel.c.taxText || "Tax"
            onTapped: screen.app.toggleCustomTax()
        }
        Label {
            x: 344; y: 268; width: 256; wrapMode: Text.WordWrap; color: "#4a545e"
            visible: !!customPanel.c.taxEnabled
            text: customPanel.c.taxNote || ""
        }
        Row {
            y: 520
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelCustomAmount() }
            Btn { width: 240; height: 72; primary: true; text: customPanel.c.action || "Add"; enabled: !!customPanel.c.valid; onTapped: screen.app.acceptCustomAmount() }
        }
        Label { y: 608; width: 592; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: screen.v.parkedOpen
        Label { y: 10; width: 460; font.pixelSize: 28; font.bold: true; text: "Parked baskets" }
        Btn { x: 472; y: 0; width: 128; height: 56; text: "Back"; onTapped: screen.app.closeParked() }
        Item {
            y: 64
            width: 600
            height: 528
            Label {
                visible: screen.v.parkedCount === 0
                anchors.centerIn: parent
                color: "#5b6670"
                font.pixelSize: 22
                text: "No parked baskets"
            }
            Column {
                spacing: 8
                Repeater {
                    model: screen.v.parked
                    Rectangle {
                        id: held
                        required property var modelData
                        property bool confirming: held.modelData.confirming
                        width: 600
                        height: 126
                        radius: 8
                        color: "white"
                        border.color: held.modelData.earlier ? "#a3261b" : "#c3cad1"
                        Label { x: 12; y: 2; width: 560 - heldTotal.width; font.pixelSize: 19; font.bold: true; text: held.modelData.label }
                        Label { id: heldTotal; anchors.right: parent.right; anchors.rightMargin: 12; y: 2; font.pixelSize: 20; font.bold: true; text: held.modelData.total }
                        Label { x: 12; y: 25; width: 576; font.pixelSize: 14; color: held.modelData.earlier ? "#a3261b" : "#4a545e"; text: held.modelData.meta }
                        Label { x: 12; y: 41; width: 576 - heldWarnings.width - 12; font.pixelSize: 14; color: "#4a545e"; text: held.modelData.discounts }
                        Label { id: heldWarnings; anchors.right: parent.right; anchors.rightMargin: 12; y: 41; font.pixelSize: 14; font.bold: true; color: "#a3261b"; text: held.modelData.warnings }
                        Row {
                            visible: !held.confirming
                            x: 12
                            y: 59
                            spacing: 8
                            Btn { width: 240; height: 64; primary: true; text: "Resume"; enabled: !screen.v.frozen; onTapped: screen.app.resumeParked(held.modelData.id) }
                            Btn { width: 152; height: 64; text: "Note"; onTapped: screen.app.editParkedNote(held.modelData.id) }
                            Btn { width: 168; height: 64; danger: true; text: "Discard"; onTapped: screen.app.askDiscardParked(held.modelData.id) }
                        }
                        // Keep it takes the place of Discard, so a double tap discards nothing.
                        Row {
                            visible: held.confirming
                            x: 12
                            y: 59
                            spacing: 8
                            Label { width: 240; height: 64; verticalAlignment: Text.AlignVCenter; font.bold: true; text: "Discard this basket?" }
                            Btn { width: 152; height: 64; danger: true; text: "Discard it"; onTapped: screen.app.confirmDiscardParked(held.modelData.id) }
                            Btn { width: 168; height: 64; text: "Keep it"; onTapped: screen.app.cancelDiscardParked() }
                        }
                    }
                }
            }
        }
        Pager { y: 600; page: screen.v.parkedPage; pages: screen.v.parkedPages; onTurned: function(delta) { screen.app.turnParked(delta) } }
        Message { app: screen.app; y: 664; width: 600; height: 32; wrapMode: Text.NoWrap }
    }

    Cart { app: screen.app; x: 616; y: 64 }

    Rectangle {
        anchors.fill: parent
        visible: !!screen.v.notice.title
        color: "#99000000"
        MouseArea { anchors.fill: parent }
        Rectangle {
            anchors.centerIn: parent
            width: 720
            // One height for every page, so that Next stays where it is.
            height: 164 + (screen.v.notice.pages > 1 ? 376 : noticeLines.height)
            radius: 12
            color: "white"
            Label { x: 24; y: 16; width: 672; font.pixelSize: 24; font.bold: true; text: screen.v.notice.title || "" }
            Column {
                id: noticeLines
                x: 24
                y: 56
                spacing: 8
                Repeater {
                    model: screen.v.notice.lines || []
                    Label { required property var modelData; width: 672; wrapMode: Text.WordWrap; maximumLineCount: 2; text: modelData }
                }
            }
            Row {
                x: 24
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 104
                spacing: 8
                visible: screen.v.notice.pages > 1
                Btn { width: 216; text: "Previous"; enabled: screen.v.notice.page > 0; onTapped: screen.app.turnNotice(-1) }
                Label { width: 224; height: 56; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; text: "Page " + (screen.v.notice.page + 1) + " of " + screen.v.notice.pages }
                Btn { width: 216; text: "Next"; enabled: screen.v.notice.page + 1 < screen.v.notice.pages; onTapped: screen.app.turnNotice(1) }
            }
            Btn { x: 24; anchors.bottom: parent.bottom; anchors.bottomMargin: 16; width: 328; height: 72; text: "Hold it again"; onTapped: screen.app.answerNotice(false) }
            Btn { x: 368; anchors.bottom: parent.bottom; anchors.bottomMargin: 16; width: 328; height: 72; primary: true; text: screen.v.notice.action || ""; onTapped: screen.app.answerNotice(true) }
        }
    }

    Rectangle {
        anchors.fill: parent
        visible: screen.v.ask !== ""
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
                text: "The count says there is not enough " + screen.v.ask + "."
            }
            Btn { x: 24; y: 144; width: 228; height: 72; text: "Don't add it"; onTapped: screen.app.answer(false) }
            Btn { x: 268; y: 144; width: 228; height: 72; primary: true; text: "Sell anyway"; onTapped: screen.app.answer(true) }
        }
    }
}
