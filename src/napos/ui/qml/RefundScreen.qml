import QtQuick

Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var r: v.refund
    property string mode: r.mode || ""
    property bool exchange: (r.flow || "refund") === "exchange"
    property bool browsing: exchange && !!r.browsing
    property var given: r.gives || []
    property bool brief: given.length > 3  // on one line each, so that all of them fit
    property int fits: mode === "sale" ? 7 : 20
    property bool typing: !!(r.typing && r.typing.name)
    Header { app: screen.app;
        title: screen.r.title || "Sales"
        admin: true
        adminNav: true
        showAdmin: screen.mode === "list"
        // Keep the 144px slot in list mode so Admin is not where Sales list is,
        // so that a double tap on Sales list stays in the list.
        actions: Item {
            width: 144
            height: 48
            Btn {
                anchors.fill: parent
                visible: screen.mode !== "list"
                text: screen.mode === "review" ? "Change" : (screen.browsing ? "Back" : "Sales list")
                onTapped: screen.app.refundBack()
            }
        }
    }

    // ----- the list of past sales -----
    Item {
        visible: screen.mode === "list"
        Row {
            x: 8; y: 64; spacing: 8
            Repeater {
                model: [["all", "All", 64], ["today", "Today", 84], ["yesterday", "Yesterday", 116], ["week", "7 days", 84]]
                Btn {
                    width: modelData[2]; height: 48; size: 16
                    selected: (screen.r.datePreset || "all") === modelData[0]
                    text: modelData[1]
                    onTapped: screen.app.refundDatePreset(modelData[0])
                }
            }
            Btn {
                width: 140; height: 48; size: 16
                selected: !!(screen.r.query)
                text: screen.r.query ? screen.r.query : "Search"
                onTapped: screen.app.refundSearch()
            }
            Btn {
                width: 72; height: 48; size: 16
                enabled: !!(screen.r.filtered)
                text: "Reset"
                onTapped: screen.app.refundResetFilters()
            }
        }
        Label {
            x: 16; y: 132
            visible: screen.mode === "list" && (screen.r.sales || []).length === 0
            text: screen.r.filtered ? "No matching sales." : "No sales yet."
        }
        Column {
            x: 8; y: 120; spacing: 6
            Repeater {
                model: screen.mode === "list" ? screen.r.sales : []
                Btn {
                    width: 600; height: 64
                    text: "Sale " + modelData.number + "   " + modelData.when + "   " + modelData.clerk + "   " + modelData.total + (modelData.refunded ? "   (has a refund)" : "")
                    onTapped: screen.app.refundOpen(modelData.number)
                }
            }
        }
        Pager {
            x: 8; y: 696
            barHeight: 64
            prevText: "Newer"
            nextText: "Older"
            page: screen.r.page || 0
            pages: screen.r.pages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Label { x: 652; y: 80; text: "Or type the receipt number" }
        Label { x: 652; y: 112; font.pixelSize: 40; text: screen.v.entry || "-" }
        Keypad { app: screen.app; x: 652; y: 176; allowDecimal: false }
        Btn { x: 652; y: 512; width: 328; height: 72; primary: true; text: "Open that sale"; enabled: screen.v.entry !== ""; reason: "Enter receipt number"; onTapped: screen.app.refundOpenTyped() }
        Label { x: 652; y: 600; width: 360; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    // ----- Refund / Exchange mode toggle -----
    Row {
        x: 8; y: 64; spacing: 8
        visible: screen.mode === "sale" && !screen.typing && !screen.browsing
        Btn {
            width: 296; height: 48; size: 18
            selected: !screen.exchange
            text: "Refund"
            onTapped: screen.app.refundSetFlow("refund")
        }
        Btn {
            width: 296; height: 48; size: 18
            selected: screen.exchange
            text: "Exchange"
            onTapped: screen.app.refundSetFlow("exchange")
        }
    }

    // ----- choosing what came back (Refund mode) -----
    Item {
        visible: screen.mode === "sale" && !screen.exchange && !screen.typing
        Column {
            x: 8; y: 120; spacing: 6
            Repeater {
                model: screen.mode === "sale" && !screen.exchange ? screen.r.rows : []
                Rectangle {
                    width: 600; height: 104; radius: 8; color: "white"; border.color: "#c3cad1"
                    Label { x: 12; y: 6; width: 440; elide: Text.ElideRight; font.bold: true; text: modelData.name }
                    Label { x: 12; y: 29; width: 576; font.pixelSize: 15; color: "#4a545e"; text: modelData.sold }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 8; font.pixelSize: 22; text: modelData.amount }
                    Btn { x: 12; y: 50; width: 220; height: 48; visible: modelData.counted; selected: modelData.restock; text: modelData.restock ? "Back into stock: yes" : "Back into stock: no"; onTapped: screen.app.refundRestock(modelData.row) }
                    Row {
                        x: 260; y: 50; spacing: 8
                        Btn { width: 64; height: 48; size: 26; text: "\u2212"; enabled: modelData.left; onTapped: screen.app.refundStep(modelData.row, -1) }
                        Btn { width: 80; height: 48; size: 22; text: modelData.back; enabled: modelData.left; onTapped: screen.app.refundType(modelData.row) }
                        Btn { width: 64; height: 48; size: 26; text: "+"; enabled: modelData.left; onTapped: screen.app.refundStep(modelData.row, 1) }
                        Btn { width: 96; height: 48; text: "All"; enabled: modelData.left; onTapped: screen.app.refundLineAll(modelData.row) }
                    }
                }
            }
        }
        Row {
            x: 8; y: 568; spacing: 8
            id: actions
            property int each: (600 - 8 * (1 + (screen.r.canReprint ? 1 : 0) + (screen.r.canCorrect ? 1 : 0))) / (2 + (screen.r.canReprint ? 1 : 0) + (screen.r.canCorrect ? 1 : 0))
            Btn { width: actions.each; height: 64; text: "Everything"; onTapped: screen.app.refundAll(true) }
            Btn { width: actions.each; height: 64; text: "Clear"; onTapped: screen.app.refundAll(false) }
            Btn {
                visible: !!(screen.r.canReprint)
                width: actions.each; height: 64
                enabled: !screen.r.printing
                text: screen.r.printing ? "Printing" : "Reprint receipt"
                onTapped: screen.app.refundReprint()
            }
            Btn {
                visible: !!(screen.r.canCorrect)
                width: actions.each; height: 64
                size: 16
                text: "Correct payment"
                onTapped: screen.app.correctionOpen()
            }
        }
        Pager {
            x: 8; y: 640
            visible: screen.mode === "sale" && !screen.exchange && screen.r.pages > 1
            page: screen.r.page || 0
            pages: screen.r.pages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Label {
            x: 8; y: 704; width: 600; wrapMode: Text.WordWrap; font.bold: true
            color: (!screen.r.printerAlert && !screen.v.message && !!screen.r.reprintStatus) ? "#1f5c24" : "#a3261b"
            text: screen.r.printerAlert || screen.v.message || screen.r.reprintStatus || ""
        }
    }

    // ----- Exchange mode: Coming back + Replacement items (left column) -----
    Item {
        visible: screen.mode === "sale" && screen.exchange && !screen.typing && !screen.browsing
        Column {
            x: 8; y: 120; width: 600; spacing: 8

            Item {
                width: 600; height: (screen.r.pages || 1) > 1 ? 48 : 24
                Label {
                    anchors.verticalCenter: parent.verticalCenter
                    font.pixelSize: 18; font.bold: true
                    text: "Coming back"
                }
                Row {
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 8
                    visible: (screen.r.pages || 1) > 1
                    Btn { width: 48; height: 48; text: "<"; enabled: (screen.r.page || 0) > 0; onTapped: screen.app.refundTurn(-1) }
                    Label {
                        anchors.verticalCenter: parent.verticalCenter
                        font.pixelSize: 15; color: "#4a545e"
                        text: ((screen.r.page || 0) + 1) + " / " + (screen.r.pages || 1)
                    }
                    Btn { width: 48; height: 48; text: ">"; enabled: (screen.r.page || 0) + 1 < (screen.r.pages || 1); onTapped: screen.app.refundTurn(1) }
                }
            }

            Column {
                width: 600; spacing: 6
                Repeater {
                    model: screen.mode === "sale" && screen.exchange && !screen.browsing ? screen.r.rows : []
                    Rectangle {
                        width: 600; height: 100; radius: 8; color: "white"; border.color: "#c3cad1"
                        Label { x: 12; y: 6; width: 440; elide: Text.ElideRight; font.bold: true; text: modelData.name }
                        Label { x: 12; y: 28; width: 576; font.pixelSize: 15; color: "#4a545e"; text: modelData.sold }
                        Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 8; font.pixelSize: 22; font.bold: true; text: modelData.amount }
                        Btn { x: 12; y: 46; width: 220; height: 48; size: 16; visible: modelData.counted; selected: modelData.restock; text: modelData.restock ? "Back into stock: yes" : "Back into stock: no"; onTapped: screen.app.refundRestock(modelData.row) }
                        Row {
                            x: 260; y: 46; spacing: 8
                            Btn { width: 64; height: 48; size: 26; text: "\u2212"; enabled: modelData.left; onTapped: screen.app.refundStep(modelData.row, -1) }
                            Btn { width: 80; height: 48; size: 22; text: modelData.back; enabled: modelData.left; onTapped: screen.app.refundType(modelData.row) }
                            Btn { width: 64; height: 48; size: 26; text: "+"; enabled: modelData.left; onTapped: screen.app.refundStep(modelData.row, 1) }
                            Btn { width: 96; height: 48; text: "All"; enabled: modelData.left; onTapped: screen.app.refundLineAll(modelData.row) }
                        }
                    }
                }
            }

            Item {
                width: 600; height: (screen.r.replacementPages || 1) > 1 ? 48 : 24
                Label {
                    anchors.verticalCenter: parent.verticalCenter
                    font.pixelSize: 18; font.bold: true
                    text: "Replacement items"
                }
                Row {
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 8
                    visible: (screen.r.replacementPages || 1) > 1
                    Btn { width: 48; height: 48; text: "<"; enabled: (screen.r.replacementPage || 0) > 0; onTapped: screen.app.exchangeReplacementTurn(-1) }
                    Label {
                        anchors.verticalCenter: parent.verticalCenter
                        font.pixelSize: 15; color: "#4a545e"
                        text: ((screen.r.replacementPage || 0) + 1) + " / " + (screen.r.replacementPages || 1)
                    }
                    Btn { width: 48; height: 48; text: ">"; enabled: (screen.r.replacementPage || 0) + 1 < (screen.r.replacementPages || 1); onTapped: screen.app.exchangeReplacementTurn(1) }
                }
            }

            Row {
                width: 600; spacing: 8
                Btn {
                    width: 472; height: 48; size: 16
                    text: screen.r.browseQuery ? screen.r.browseQuery : "Scan barcode or search product..."
                    onTapped: screen.app.exchangeSearch()
                }
                Btn {
                    width: 120; height: 48; size: 18
                    text: "Browse"
                    onTapped: screen.app.exchangeBrowse(true)
                }
            }

            Label {
                visible: (screen.r.replacements || []).length === 0
                width: 600; wrapMode: Text.WordWrap; font.pixelSize: 16; color: "#4a545e"
                text: "Scan a barcode, search by name or code, or tap Browse to add a replacement item."
            }

            Column {
                width: 600; spacing: 6
                Repeater {
                    model: screen.mode === "sale" && screen.exchange && !screen.browsing ? screen.r.replacements : []
                    Rectangle {
                        width: 600; height: 100; radius: 8; color: "white"; border.color: "#c3cad1"
                        Label { x: 12; y: 6; width: 440; elide: Text.ElideRight; font.bold: true; text: modelData.name }
                        Label { x: 12; y: 28; width: 440; font.pixelSize: 15; color: "#4a545e"; text: modelData.unitPrice }
                        Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 8; font.pixelSize: 22; font.bold: true; text: modelData.amount }
                        Row {
                            x: 12; y: 46; spacing: 8
                            Btn { width: 64; height: 48; size: 26; text: "\u2212"; onTapped: screen.app.exchangeStepReplacement(modelData.index, -1) }
                            Rectangle {
                                width: 64; height: 48; radius: 8; color: "#f8f9fb"; border.color: "#c3cad1"
                                Label { anchors.centerIn: parent; font.pixelSize: 20; font.bold: true; text: modelData.quantity }
                            }
                            Btn { width: 64; height: 48; size: 26; text: "+"; onTapped: screen.app.exchangeStepReplacement(modelData.index, 1) }
                        }
                        Btn {
                            anchors.right: parent.right; anchors.rightMargin: 12; y: 46
                            width: 112; height: 48; size: 17; danger: true
                            text: "Remove"
                            onTapped: screen.app.exchangeRemoveReplacement(modelData.index)
                        }
                    }
                }
            }
        }
        Label {
            x: 8; y: 720; width: 600; wrapMode: Text.WordWrap; font.bold: true; color: "#a3261b"
            text: screen.v.message || ""
        }
    }

    // ----- Exchange mode: inline replacement catalog picker -----
    Item {
        visible: screen.mode === "sale" && screen.browsing && !screen.typing
        Row {
            x: 8; y: 64; spacing: 8
            Btn {
                width: 344; height: 48; size: 16
                selected: !!(screen.r.browseQuery)
                text: screen.r.browseQuery ? screen.r.browseQuery : "Search name, barcode or code"
                onTapped: screen.app.exchangeSearch()
            }
            Btn {
                width: 100; height: 48; size: 16
                enabled: !!(screen.r.browseQuery)
                text: "Clear"
                onTapped: screen.app.exchangeClearSearch()
            }
            Btn {
                width: 140; height: 48; size: 18; primary: true
                text: "Done"
                onTapped: screen.app.exchangeBrowse(false)
            }
        }
        Label {
            x: 16; y: 132
            visible: screen.browsing && (screen.r.browseItems || []).length === 0
            text: "No matching products."
        }
        Grid {
            x: 8; y: 120; columns: 2; spacing: 8
            Repeater {
                model: screen.browsing ? screen.r.browseItems : []
                Rectangle {
                    width: 296; height: 96; radius: 8
                    color: tileArea.pressed ? "#d5dbe1" : "#ffffff"
                    border.color: "#8b949e"
                    Label {
                        x: 12; y: 10; width: 196
                        wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight
                        font.pixelSize: 15; font.bold: true
                        text: modelData.name
                    }
                    Label {
                        x: 12; anchors.bottom: parent.bottom; anchors.bottomMargin: 10; width: 196
                        visible: !!(modelData.code)
                        elide: Text.ElideRight; font.pixelSize: 13; color: "#4a545e"
                        text: modelData.code || ""
                    }
                    Label {
                        anchors.right: parent.right; anchors.rightMargin: 12
                        anchors.verticalCenter: parent.verticalCenter
                        font.pixelSize: 18; font.bold: true
                        text: modelData.price
                    }
                    MouseArea {
                        id: tileArea
                        anchors.fill: parent
                        onClicked: screen.app.exchangeAddProduct(modelData.key)
                    }
                }
            }
        }
        Pager {
            x: 8; y: 640
            visible: screen.browsing && (screen.r.browsePages || 1) > 1
            page: screen.r.browsePage || 0
            pages: screen.r.browsePages || 1
            onTurned: function(delta) { screen.app.exchangeBrowseTurn(delta) }
        }
        Label {
            x: 8; y: 704; width: 600; wrapMode: Text.WordWrap; font.bold: true; color: "#a3261b"
            text: screen.v.message || ""
        }
    }

    Item {
        visible: screen.typing
        Label { x: 16; y: 72; width: 580; elide: Text.ElideRight; font.pixelSize: 28; font.bold: true; text: screen.typing ? screen.r.typing.name : "" }
        Label { x: 16; y: 116; text: screen.typing ? screen.r.typing.ask : "" }
        Label { x: 16; y: 150; font.pixelSize: 48; text: screen.v.entry || "0" }
        Keypad { app: screen.app; x: 16; y: 224; allowDecimal: !!(screen.typing && screen.r.typing.allowDecimal) }
        Btn { x: 16; y: 560; width: 160; height: 72; text: "Cancel"; onTapped: screen.app.refundTypeCancel() }
        Btn { x: 184; y: 560; width: 160; height: 72; primary: true; text: "Set"; enabled: screen.v.entry !== ""; reason: "Enter a quantity"; onTapped: screen.app.refundTyped() }
        Label { x: 16; y: 648; width: 580; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    // ----- the returned goods, to read back before confirming (Refund mode) -----
    Item {
        visible: screen.mode === "review" && !screen.exchange
        Column {
            x: 16; y: 72; spacing: 10
            Label { font.pixelSize: 24; font.bold: true; text: "Coming back" }
            Repeater {
                model: screen.mode === "review" && !screen.exchange ? screen.r.returned : []
                Label { width: 580; elide: Text.ElideRight; text: modelData.quantity + " \u00d7 " + modelData.name + (modelData.restock ? "  (back into stock)" : "") }
            }
        }
        Pager {
            x: 8; y: 520
            visible: screen.mode === "review" && !screen.exchange && screen.r.reviewPages > 1
            page: screen.r.reviewPage || 0
            pages: screen.r.reviewPages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Label { x: 16; y: 592; width: 580; text: screen.mode === "review" && !screen.exchange ? "Reason: " + screen.r.reason : "" }
        Label { x: 16; y: 626; width: 580; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
        // Not where Review was, so a double tap cannot save a refund unread.
        Btn { x: 8; y: 688; width: 600; height: 72; primary: true; size: 22; text: "Confirm refund"; onTapped: screen.app.refundConfirm() }
    }

    // ----- Exchange review (left column) -----
    Item {
        visible: screen.mode === "review" && screen.exchange
        Column {
            x: 16; y: 72; width: 580; spacing: 10
            Label { font.pixelSize: 22; font.bold: true; text: "Coming back" }
            Repeater {
                model: screen.mode === "review" && screen.exchange ? screen.r.returned : []
                Label { width: 580; elide: Text.ElideRight; text: modelData.quantity + " \u00d7 " + modelData.name + (modelData.restock ? "  (back into stock)" : "") }
            }
            Label { font.pixelSize: 22; font.bold: true; topPadding: 12; text: "Replacement items" }
            Repeater {
                model: screen.mode === "review" && screen.exchange ? screen.r.allReplacements : []
                Label { width: 580; elide: Text.ElideRight; text: modelData.quantity + " \u00d7 " + modelData.name + "  (" + modelData.amount + ")" }
            }
        }
        Label { x: 16; y: 592; width: 580; text: screen.mode === "review" && screen.exchange ? "Reason: " + screen.r.reason : "" }
        Label { x: 16; y: 626; width: 580; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
        // Placed on the left so a double tap on Review exchange cannot confirm unread.
        Btn { x: 8; y: 688; width: 600; height: 72; primary: true; size: 22; text: "Confirm exchange"; onTapped: screen.app.refundConfirm() }
    }

    // ----- what goes back to the customer (Refund mode right column) -----
    Column {
        x: 624; y: 64; spacing: 8
        visible: !screen.exchange && ((screen.mode === "sale" && !screen.typing) || screen.mode === "review")
        Label { width: 392; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; color: "#4a545e"; text: screen.r.paid || "" }
        Label { font.pixelSize: 24; text: "Give back" }
        Label { visible: !screen.r.gives || screen.r.gives.length === 0; font.pixelSize: 48; font.bold: true; text: "$0.00" }
        Repeater {
            model: !screen.exchange && !screen.brief ? screen.given : []
            Column {
                Label { font.pixelSize: 36; font.bold: true; text: modelData.amount }
                Label { width: 392; wrapMode: Text.WordWrap; text: modelData.label }
            }
        }
        Column {
            spacing: 4
            visible: screen.brief
            Repeater {
                model: !screen.exchange && screen.brief ? screen.given.slice(0, screen.fits) : []
                Item {
                    width: 392; height: 24
                    Label { width: 104; font.pixelSize: 20; font.bold: true; text: modelData.amount }
                    Label { x: 112; width: 280; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 16; text: modelData.label }
                }
            }
            Label { visible: screen.given.length > screen.fits; font.pixelSize: 16; text: "and " + (screen.given.length - screen.fits) + " more, listed on the review" }
        }
        Label { visible: !!screen.r.forfeited; width: 392; wrapMode: Text.WordWrap; color: "#a3261b"; text: "Customer gives up " + (screen.r.forfeited || "") }
        Label { visible: !!screen.r.problem; width: 392; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.r.problem || "" }
    }
    Column {  // stands on the reasons, so that nothing above can push it into them
        x: 624
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 212
        spacing: 8
        visible: !screen.exchange && screen.mode === "sale" && !screen.typing
        Row {
            spacing: 8
            visible: choices.count > 0
            Repeater {
                id: choices
                model: !screen.exchange && screen.mode === "sale" ? screen.r.choices : []
                Btn { width: 192; height: 48; size: 16; selected: screen.r.choice === index; text: modelData; onTapped: screen.app.refundChoose(index) }
            }
        }
        Btn { width: 392; height: 48; visible: !!screen.r.cardPaid; selected: !!screen.r.cashInstead; text: screen.r.cashInsteadText || ""; onTapped: screen.app.refundCashInstead() }
        Label { color: "#4a545e"; text: "Customer keeps " + (screen.r.keep || "") + " of goods" }
    }
    Grid {
        x: 624; y: 564; columns: 2; spacing: 8
        visible: !screen.exchange && screen.mode === "sale" && !screen.typing
        Repeater {
            model: !screen.exchange && screen.mode === "sale" ? screen.r.reasons : []
            Btn { width: 192; height: 52; size: 16; selected: screen.r.reason === modelData; text: modelData; onTapped: screen.app.refundReason(modelData) }
        }
    }
    Btn { x: 624; y: 688; width: 392; height: 72; primary: true; size: 22; visible: !screen.exchange && screen.mode === "sale" && !screen.typing; text: screen.r.reason ? "Review" : "Choose a reason"; enabled: !!screen.r.ready; reason: screen.r.reason ? "Select items first" : ""; onTapped: screen.app.refundReview() }

    // ----- Exchange Net Settlement Panel (right column) -----
    Rectangle {
        x: 624; y: 64; width: 392; height: 696; radius: 8
        color: "white"; border.color: "#c3cad1"
        visible: screen.exchange && ((screen.mode === "sale" && !screen.typing) || screen.mode === "review")

        Column {
            x: 12; y: 12; width: 368; spacing: 8
            Label { width: 368; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; font.pixelSize: 15; color: "#4a545e"; text: screen.r.paid || "" }
            Item {
                width: 368; height: 24
                Label { anchors.left: parent.left; font.pixelSize: 16; text: "Return credit:" }
                Label { anchors.right: parent.right; font.pixelSize: 16; font.bold: true; text: screen.r.returnCredit || "$0.00" }
            }
            Item {
                width: 368; height: 24
                Label { anchors.left: parent.left; font.pixelSize: 16; text: "Replacement total:" }
                Label { anchors.right: parent.right; font.pixelSize: 16; font.bold: true; text: screen.r.replacementTotal || "$0.00" }
            }
            Rectangle { width: 368; height: 1; color: "#c3cad1" }
            Item {
                width: 368; height: 42
                Label {
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    width: 220; elide: Text.ElideRight; font.pixelSize: 17; font.bold: true
                    text: screen.r.netLabel || "Net balance"
                }
                Label {
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    font.pixelSize: 30; font.bold: true
                    color: (screen.r.netBalance || 0) === 0 && screen.r.ready ? "#14633f" : "#16202a"
                    text: screen.r.netDisplay || "$0.00"
                }
            }
            Label {
                visible: !!screen.r.rounding
                font.pixelSize: 14; color: "#4a545e"
                text: "Includes cash rounding " + (screen.r.rounding || "")
            }

            // Payment method selector when net > 0 (edit mode)
            Grid {
                width: 368; columns: 2; spacing: 8
                visible: screen.mode === "sale" && (screen.r.netBalance || 0) > 0
                Repeater {
                    model: screen.exchange && screen.mode === "sale" && (screen.r.netBalance || 0) > 0 ? (screen.r.payMethods || []) : []
                    Btn {
                        width: 180; height: 48; size: 16
                        selected: screen.r.payMethod === modelData.key
                        text: modelData.label
                        onTapped: screen.app.exchangePayMethod(modelData.key)
                    }
                }
            }

            // Payment method summary in review mode when net > 0
            Label {
                visible: screen.mode === "review" && (screen.r.netBalance || 0) > 0
                width: 368; wrapMode: Text.WordWrap; font.pixelSize: 18; font.bold: true
                text: "Collect by " + (screen.r.payMethodLabel || "")
            }

            // Tender-back breakdown when net < 0
            Column {
                width: 368; spacing: 6
                visible: (screen.r.netBalance || 0) < 0
                Repeater {
                    model: screen.exchange && (screen.r.netBalance || 0) < 0 ? screen.given : []
                    Item {
                        width: 368; height: 24
                        Label { width: 100; font.pixelSize: 18; font.bold: true; text: modelData.amount }
                        Label { x: 108; width: 260; elide: Text.ElideRight; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 15; text: modelData.label }
                    }
                }
                Btn {
                    width: 368; height: 48; size: 16
                    visible: screen.mode === "sale" && !!screen.r.cardPaid
                    selected: !!screen.r.cashInstead
                    text: screen.r.cashInsteadText || ""
                    onTapped: screen.app.refundCashInstead()
                }
            }

            Label {
                visible: !!screen.r.problem
                width: 368; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; font.pixelSize: 15
                text: screen.r.problem || ""
            }
        }

        Column {
            x: 12
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 12
            width: 368; spacing: 8
            visible: screen.mode === "sale" && !screen.typing
            Grid {
                width: 368; columns: 2; spacing: 8
                Repeater {
                    model: screen.exchange && screen.mode === "sale" ? screen.r.reasons : []
                    Btn {
                        width: 180; height: 48; size: 15
                        selected: screen.r.reason === modelData
                        text: modelData
                        onTapped: screen.app.refundReason(modelData)
                    }
                }
            }
            Btn {
                width: 368; height: 60; primary: true; size: 20
                text: screen.r.reason ? "Review exchange" : "Choose a reason"
                enabled: !!screen.r.ready
                reason: screen.r.reason ? "Select returned & replacement items" : ""
                onTapped: screen.app.refundReview()
            }
        }
    }

    // ----- saved (Refund mode) -----
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 120; spacing: 16
        visible: screen.mode === "done" && !screen.exchange
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 32; font.bold: true; text: "Refund saved. Give back:" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && !screen.exchange && screen.r.gives.length === 0; font.pixelSize: 56; font.bold: true; text: "$0.00" }
        Repeater {
            model: screen.mode === "done" && !screen.exchange ? screen.given : []
            Grid {
                anchors.horizontalCenter: parent.horizontalCenter
                columns: screen.brief ? 2 : 1
                columnSpacing: 16
                horizontalItemAlignment: Grid.AlignHCenter
                verticalItemAlignment: Grid.AlignVCenter
                Label { font.pixelSize: screen.brief ? 28 : 56; font.bold: true; text: modelData.amount }
                Label { text: modelData.label }
            }
        }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: !!screen.r.forfeited; text: "Customer gave up " + (screen.r.forfeited || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: !!screen.r.openByKey; font.pixelSize: 24; font.bold: true; text: "Open the drawer with its key." }
        Message { app: screen.app; anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && !screen.exchange && text !== ""; width: 800; horizontalAlignment: Text.AlignHCenter }
        Btn { anchors.horizontalCenter: parent.horizontalCenter; width: 328; height: 72; primary: true; text: "Done"; onTapped: screen.app.refundBack() }
    }

    // ----- saved (Exchange mode) -----
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 100; spacing: 14
        visible: screen.mode === "done" && screen.exchange
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 32; font.bold: true; text: "Exchange saved." }
        Label {
            anchors.horizontalCenter: parent.horizontalCenter
            font.pixelSize: 20; color: "#4a545e"
            text: "Replacement sale #" + (screen.r.replacementNumber || "")
        }
        Label {
            anchors.horizontalCenter: parent.horizontalCenter
            visible: !!screen.r.evenExchange
            font.pixelSize: 40; font.bold: true; color: "#14633f"
            text: "Even exchange  \u00b7  $0.00"
        }
        Label {
            anchors.horizontalCenter: parent.horizontalCenter
            visible: (screen.r.netBalance || 0) > 0
            font.pixelSize: 36; font.bold: true
            text: "Collected " + (screen.r.collected || "")
        }
        Label {
            anchors.horizontalCenter: parent.horizontalCenter
            visible: (screen.r.netBalance || 0) < 0
            font.pixelSize: 24; font.bold: true
            text: "Give back:"
        }
        Repeater {
            model: screen.mode === "done" && screen.exchange && (screen.r.netBalance || 0) < 0 ? screen.given : []
            Grid {
                anchors.horizontalCenter: parent.horizontalCenter
                columns: screen.brief ? 2 : 1
                columnSpacing: 16
                horizontalItemAlignment: Grid.AlignHCenter
                verticalItemAlignment: Grid.AlignVCenter
                Label { font.pixelSize: screen.brief ? 28 : 44; font.bold: true; text: modelData.amount }
                Label { text: modelData.label }
            }
        }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: !!screen.r.openByKey; font.pixelSize: 24; font.bold: true; text: "Open the drawer with its key." }
        Label {
            anchors.horizontalCenter: parent.horizontalCenter
            visible: !!(screen.r.printerAlert || screen.r.reprintStatus)
            font.bold: true
            color: screen.r.printerAlert ? "#a3261b" : "#1f5c24"
            text: screen.r.printerAlert || screen.r.reprintStatus || ""
        }
        Message { app: screen.app; anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && screen.exchange && text !== ""; width: 800; horizontalAlignment: Text.AlignHCenter }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 12
            Btn {
                visible: !!(screen.r.canReprint)
                width: 240; height: 72
                enabled: !screen.r.printing
                text: screen.r.printing ? "Printing" : "Reprint receipt"
                onTapped: screen.app.refundReprint()
            }
            Btn { width: 328; height: 72; primary: true; text: "Done"; onTapped: screen.app.refundBack() }
        }
    }
}
