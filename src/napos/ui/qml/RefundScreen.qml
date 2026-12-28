import QtQuick

Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var r: v.refund
    property string mode: r.mode || ""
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
                text: screen.mode === "review" ? "Change" : "Sales list"
                onTapped: screen.app.refundBack()
            }
        }
    }

    AdminNavBar { app: screen.app; active: "refund" }

    // ----- the list of past sales -----
    Item {
        visible: screen.mode === "list"
        Row {
            x: 8; y: 120; spacing: 8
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
            x: 16; y: 184
            visible: screen.mode === "list" && (screen.r.sales || []).length === 0
            text: screen.r.filtered ? "No matching sales." : "No sales yet."
        }
        Column {
            x: 8; y: 174; spacing: 5
            Repeater {
                model: screen.mode === "list" ? screen.r.sales : []
                Btn {
                    width: 600; height: 58
                    text: "Sale " + modelData.number + "   " + modelData.when + "   " + modelData.clerk + "   " + modelData.total + (modelData.refunded ? "   (has a refund)" : "")
                    onTapped: screen.app.refundOpen(modelData.number)
                }
            }
        }
        Pager {
            x: 8; y: 696
            barHeight: 60
            prevText: "Newer"
            nextText: "Older"
            page: screen.r.page || 0
            pages: screen.r.pages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Label { x: 652; y: 120; text: "Or type the receipt number" }
        Label { x: 652; y: 148; font.pixelSize: 40; text: screen.v.entry || "-" }
        Keypad { app: screen.app; x: 652; y: 204; allowDecimal: false }
        Btn { x: 652; y: 532; width: 328; height: 68; primary: true; text: "Open that sale"; enabled: screen.v.entry !== ""; reason: "Enter receipt number"; onTapped: screen.app.refundOpenTyped() }
        Label { x: 652; y: 612; width: 360; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    // ----- choosing what came back -----
    Item {
        visible: screen.mode === "sale" && !screen.typing
        Column {
            x: 8; y: 120; spacing: 6
            Repeater {
                model: screen.mode === "sale" ? screen.r.rows : []
                Rectangle {
                    width: 600; height: 108; radius: 8; color: "white"; border.color: "#c3cad1"
                    Label { x: 12; y: 6; width: 440; elide: Text.ElideRight; font.bold: true; text: modelData.name }
                    Label { x: 12; y: 30; width: 576; font.pixelSize: 15; color: "#4a545e"; text: modelData.sold }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 8; font.pixelSize: 22; text: modelData.amount }
                    Btn { x: 12; y: 54; width: 220; height: 48; visible: modelData.counted; selected: modelData.restock; text: modelData.restock ? "Back into stock: yes" : "Back into stock: no"; onTapped: screen.app.refundRestock(modelData.row) }
                    Row {
                        x: 260; y: 54; spacing: 8
                        Btn { width: 64; height: 48; size: 26; text: "\u2212"; enabled: modelData.left; onTapped: screen.app.refundStep(modelData.row, -1) }
                        Btn { width: 80; height: 48; size: 22; text: modelData.back; enabled: modelData.left; onTapped: screen.app.refundType(modelData.row) }
                        Btn { width: 64; height: 48; size: 26; text: "+"; enabled: modelData.left; onTapped: screen.app.refundStep(modelData.row, 1) }
                        Btn { width: 96; height: 48; text: "All"; enabled: modelData.left; onTapped: screen.app.refundLineAll(modelData.row) }
                    }
                }
            }
        }
        Row {
            x: 8; y: 580; spacing: 8
            id: actions
            property int each: (600 - 8 * (1 + (screen.r.canReprint ? 1 : 0) + (screen.r.canCorrect ? 1 : 0))) / (2 + (screen.r.canReprint ? 1 : 0) + (screen.r.canCorrect ? 1 : 0))
            Btn { width: actions.each; height: 56; text: "Everything"; onTapped: screen.app.refundAll(true) }
            Btn { width: actions.each; height: 56; text: "Clear"; onTapped: screen.app.refundAll(false) }
            Btn {
                visible: !!(screen.r.canReprint)
                width: actions.each; height: 56
                enabled: !screen.r.printing
                text: screen.r.printing ? "Printing" : "Reprint receipt"
                onTapped: screen.app.refundReprint()
            }
            Btn {
                visible: !!(screen.r.canCorrect)
                width: actions.each; height: 56
                size: 16
                text: "Correct payment"
                onTapped: screen.app.correctionOpen()
            }
        }
        Pager {
            x: 8; y: 644; barHeight: 52
            visible: screen.mode === "sale" && screen.r.pages > 1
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

    Item {
        visible: screen.typing
        Label { x: 16; y: 120; width: 580; elide: Text.ElideRight; font.pixelSize: 28; font.bold: true; text: screen.typing ? screen.r.typing.name : "" }
        Label { x: 16; y: 160; text: screen.typing ? screen.r.typing.ask : "" }
        Label { x: 16; y: 192; font.pixelSize: 44; text: screen.v.entry || "0" }
        Keypad { app: screen.app; x: 16; y: 256; keyHeight: 64; allowDecimal: !!(screen.typing && screen.r.typing.allowDecimal) }
        Btn { x: 16; y: 552; width: 160; height: 64; text: "Cancel"; onTapped: screen.app.refundTypeCancel() }
        Btn { x: 184; y: 552; width: 160; height: 64; primary: true; text: "Set"; enabled: screen.v.entry !== ""; reason: "Enter a quantity"; onTapped: screen.app.refundTyped() }
        Label { x: 16; y: 628; width: 580; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    // ----- the returned goods, to read back before confirming -----
    Item {
        visible: screen.mode === "review"
        Column {
            x: 16; y: 120; spacing: 6
            Label { font.pixelSize: 24; font.bold: true; text: "Coming back" }
            Repeater {
                model: screen.mode === "review" ? screen.r.returned : []
                Label { width: 580; elide: Text.ElideRight; text: modelData.quantity + " \u00d7 " + modelData.name + (modelData.restock ? "  (back into stock)" : "") }
            }
        }
        Pager {
            x: 8; y: 528; barHeight: 48
            visible: screen.mode === "review" && screen.r.reviewPages > 1
            page: screen.r.reviewPage || 0
            pages: screen.r.reviewPages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Label { x: 16; y: 588; width: 580; text: screen.mode === "review" ? "Reason: " + screen.r.reason : "" }
        Label { x: 16; y: 622; width: 580; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
        // Not where Review was, so a double tap cannot save a refund unread.
        Btn { x: 8; y: 688; width: 600; height: 72; primary: true; size: 22; text: "Confirm refund"; onTapped: screen.app.refundConfirm() }
    }

    // ----- what goes back to the customer -----
    Column {
        x: 624; y: 120; spacing: 6
        visible: (screen.mode === "sale" && !screen.typing) || screen.mode === "review"
        Label { width: 392; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; color: "#4a545e"; text: screen.r.paid || "" }
        Label { font.pixelSize: 24; text: "Give back" }
        Label { visible: !screen.r.gives || screen.r.gives.length === 0; font.pixelSize: 48; font.bold: true; text: "$0.00" }
        Repeater {
            model: screen.brief ? [] : screen.given
            Column {
                Label { font.pixelSize: 36; font.bold: true; text: modelData.amount }
                Label { width: 392; wrapMode: Text.WordWrap; text: modelData.label }
            }
        }
        Column {
            spacing: 4
            visible: screen.brief
            Repeater {
                model: screen.brief ? screen.given.slice(0, screen.fits) : []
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
        visible: screen.mode === "sale" && !screen.typing
        Row {
            spacing: 8
            visible: choices.count > 0
            Repeater {
                id: choices
                model: screen.mode === "sale" ? screen.r.choices : []
                Btn { width: 192; height: 48; size: 16; selected: screen.r.choice === index; text: modelData; onTapped: screen.app.refundChoose(index) }
            }
        }
        Btn { width: 392; height: 48; visible: !!screen.r.cardPaid; selected: !!screen.r.cashInstead; text: screen.r.cashInsteadText || ""; onTapped: screen.app.refundCashInstead() }
        Label { color: "#4a545e"; text: "Customer keeps " + (screen.r.keep || "") + " of goods" }
    }
    Grid {
        x: 624; y: 564; columns: 2; spacing: 8
        visible: screen.mode === "sale" && !screen.typing
        Repeater {
            model: screen.mode === "sale" ? screen.r.reasons : []
            Btn { width: 192; height: 52; size: 16; selected: screen.r.reason === modelData; text: modelData; onTapped: screen.app.refundReason(modelData) }
        }
    }
    Btn { x: 624; y: 688; width: 392; height: 72; primary: true; size: 22; visible: screen.mode === "sale" && !screen.typing; text: screen.r.reason ? "Review" : "Choose a reason"; enabled: !!screen.r.ready; reason: screen.r.reason ? "Select items first" : ""; onTapped: screen.app.refundReview() }

    // ----- saved -----
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 120; spacing: 16
        visible: screen.mode === "done"
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 32; font.bold: true; text: "Refund saved. Give back:" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && screen.r.gives.length === 0; font.pixelSize: 56; font.bold: true; text: "$0.00" }
        Repeater {
            model: screen.mode === "done" ? screen.given : []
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
        Message { app: screen.app; anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && text !== ""; width: 800; horizontalAlignment: Text.AlignHCenter }
        Btn { anchors.horizontalCenter: parent.horizontalCenter; width: 328; height: 72; primary: true; text: "Done"; onTapped: screen.app.refundBack() }
    }
}
