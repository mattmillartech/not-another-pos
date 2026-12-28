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

    // ----- the list of past sales -----
    Item {
        visible: screen.mode === "list"
        // Date preset bar
        Row {
            x: 8; y: 64; spacing: 8
            Btn { width: 100; height: 48; size: 16; selected: screen.r.datePreset === "today"; text: "Today"; onTapped: screen.app.refundDatePreset("today") }
            Btn { width: 120; height: 48; size: 16; selected: screen.r.datePreset === "yesterday"; text: "Yesterday"; onTapped: screen.app.refundDatePreset("yesterday") }
            Btn { width: 132; height: 48; size: 16; selected: screen.r.datePreset === "last7" || screen.r.datePreset === "week"; text: "Last 7 days"; onTapped: screen.app.refundDatePreset("last7") }
            Btn { width: 72; height: 48; size: 16; selected: screen.r.datePreset === "all"; text: "All"; onTapped: screen.app.refundDatePreset("all") }
        }
        Btn {
            x: 512; y: 64; width: 96; height: 48; size: 16
            text: "Clear"
            enabled: !!screen.r.hasFilters || screen.v.entry !== ""
            onTapped: screen.app.refundResetFilters()
        }

        Label {
            x: 16; y: 128; width: 584; wrapMode: Text.WordWrap
            visible: screen.mode === "list" && (!screen.r.sales || screen.r.sales.length === 0)
            text: screen.r.hasFilters ? "No sales match these filters." : "No sales yet."
        }
        Column {
            x: 8; y: 120; spacing: 8
            Repeater {
                model: screen.mode === "list" ? screen.r.sales : []
                Row {
                    spacing: 8
                    Btn {
                        width: screen.r.canReprint ? 496 : 600
                        height: 64
                        size: 16
                        text: "Sale " + modelData.number + "   " + modelData.when + "   " + modelData.clerk + (modelData.payment ? "   " + modelData.payment : "") + "   " + modelData.total + (modelData.refunded ? "   (has a refund)" : "")
                        onTapped: screen.app.refundOpen(modelData.number)
                    }
                    Btn {
                        visible: !!screen.r.canReprint
                        width: 96; height: 64; size: 16
                        text: screen.r.printing ? "..." : "Reprint"
                        enabled: !screen.r.printing
                        onTapped: screen.app.refundReprintSale(modelData.number)
                    }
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

        // Right column: inline filters + Receipt # / Amount keypad
        Item {
            x: 624; y: 64; width: 392; height: 48
            Label { width: 68; height: 48; verticalAlignment: Text.AlignVCenter; font.pixelSize: 16; text: "Clerk" }
            Row {
                x: 72; spacing: 6
                property int chipCount: 1 + (screen.r.clerks ? screen.r.clerks.length : 0) + (screen.r.moreClerks ? 1 : 0)
                property int chipWidth: Math.floor((320 - 6 * (chipCount - 1)) / Math.max(chipCount, 1))
                Btn {
                    width: parent.chipWidth; height: 48; size: 15
                    selected: !screen.r.clerkFilter
                    text: "All"
                    onTapped: screen.app.refundClerkFilter("")
                }
                Repeater {
                    model: screen.mode === "list" ? (screen.r.clerks || []) : []
                    Btn {
                        width: parent.chipWidth; height: 48; size: 15
                        selected: screen.r.clerkFilter === modelData
                        text: modelData
                        onTapped: screen.app.refundClerkFilter(modelData)
                    }
                }
                Btn {
                    visible: !!screen.r.moreClerks
                    width: parent.chipWidth; height: 48; size: 14
                    text: "More"
                    onTapped: screen.app.refundMoreClerks()
                }
            }
        }
        Item {
            x: 624; y: 120; width: 392; height: 48
            Label { width: 68; height: 48; verticalAlignment: Text.AlignVCenter; font.pixelSize: 16; text: "Payment" }
            Row {
                x: 72; spacing: 6
                property int chipCount: 1 + (screen.r.methods ? screen.r.methods.length : 0) + (screen.r.moreMethods ? 1 : 0)
                property int chipWidth: Math.floor((320 - 6 * (chipCount - 1)) / Math.max(chipCount, 1))
                Btn {
                    width: parent.chipWidth; height: 48; size: 15
                    selected: !screen.r.methodFilter
                    text: "All"
                    onTapped: screen.app.refundMethodFilter("")
                }
                Repeater {
                    model: screen.mode === "list" ? (screen.r.methods || []) : []
                    Btn {
                        width: parent.chipWidth; height: 48; size: 15
                        selected: screen.r.methodFilter === modelData.key
                        text: modelData.label
                        onTapped: screen.app.refundMethodFilter(modelData.key)
                    }
                }
                Btn {
                    visible: !!screen.r.moreMethods
                    width: parent.chipWidth; height: 48; size: 14
                    text: "More"
                    onTapped: screen.app.refundMoreMethods()
                }
            }
        }
        Row {
            x: 624; y: 176; spacing: 8
            Btn {
                width: 192; height: 48; size: 15
                selected: !!screen.r.itemFilter
                text: screen.r.itemFilter ? "Item: " + screen.r.itemFilter : "Item: Any"
                onTapped: screen.app.refundSearchItem()
            }
            Btn {
                width: 192; height: 48; size: 15
                selected: !!screen.r.query
                text: screen.r.query ? "Find: " + screen.r.query : "Search all"
                onTapped: screen.app.refundSearch()
            }
        }
        Row {
            x: 624; y: 232; spacing: 8
            Btn { width: 192; height: 48; size: 16; selected: screen.r.keypadMode !== "amount"; text: "Receipt #"; onTapped: screen.app.refundKeypadMode("receipt") }
            Btn { width: 192; height: 48; size: 16; selected: screen.r.keypadMode === "amount"; text: "Amount"; onTapped: screen.app.refundKeypadMode("amount") }
        }
        Label {
            x: 624; y: 286; width: 392; height: 34; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight
            font.pixelSize: 26; font.bold: true
            text: screen.r.keypadMode === "amount"
                ? (screen.v.entry ? "$" + screen.v.entry : (screen.r.amountFilter ? "Amount: " + screen.r.amountFilter : "Amount: -"))
                : (screen.v.entry ? "Receipt #" + screen.v.entry : "Receipt #: -")
        }
        Keypad { app: screen.app; x: 624; y: 326; keyWidth: 125; keyHeight: 62 }
        Btn {
            x: 624; y: 606; width: 392; height: 64; primary: true; size: 20
            text: screen.r.keypadMode === "amount"
                ? (screen.v.entry !== "" ? "Filter by amount" : (screen.r.amountFilter ? "Clear amount" : "Filter by amount"))
                : "Open that sale"
            enabled: screen.r.keypadMode === "amount"
                ? (screen.v.entry !== "" || !!screen.r.amountFilter)
                : screen.v.entry !== ""
            reason: screen.r.keypadMode === "amount" ? "" : "Enter receipt number"
            onTapped: screen.r.keypadMode === "amount" ? screen.app.refundApplyAmount() : screen.app.refundOpenTyped()
        }
        Rectangle {
            x: 624; y: 678; width: 392; height: 82; radius: 8
            visible: !!screen.r.printerAlert || (screen.v.message === "" && !!screen.r.reprintStatus)
            color: screen.r.printerAlert ? "#fff8eb" : "#edf7ed"
            border.color: screen.r.printerAlert ? "#d9822b" : "#2e7d32"
            Label {
                x: 10; y: 6; width: 372; height: 70
                verticalAlignment: Text.AlignVCenter
                wrapMode: Text.WordWrap; maximumLineCount: 3; elide: Text.ElideRight
                font.pixelSize: 15; font.bold: true
                color: screen.r.printerAlert ? "#8a4b08" : "#1f5c24"
                text: screen.r.printerAlert || screen.r.reprintStatus || ""
            }
        }
        Label {
            x: 624; y: 678; width: 392; height: 82
            visible: !screen.r.printerAlert && screen.v.message !== ""
            wrapMode: Text.WordWrap; maximumLineCount: 3; elide: Text.ElideRight
            color: "#a3261b"; font.bold: true; font.pixelSize: 16
            text: screen.v.message
        }
    }

    // ----- choosing what came back -----
    Item {
        visible: screen.mode === "sale" && !screen.typing
        Column {
            x: 8; y: 64; spacing: 8
            Repeater {
                model: screen.mode === "sale" ? screen.r.rows : []
                Rectangle {
                    width: 600; height: 116; radius: 8; color: "white"; border.color: "#c3cad1"
                    Label { x: 12; y: 8; width: 440; elide: Text.ElideRight; font.bold: true; text: modelData.name }
                    Label { x: 12; y: 35; width: 576; font.pixelSize: 16; color: "#4a545e"; text: modelData.sold }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 10; font.pixelSize: 24; text: modelData.amount }
                    Btn { x: 12; y: 60; width: 220; height: 48; visible: modelData.counted; selected: modelData.restock; text: modelData.restock ? "Back into stock: yes" : "Back into stock: no"; onTapped: screen.app.refundRestock(modelData.row) }
                    Row {
                        x: 260; y: 60; spacing: 8
                        Btn { width: 64; height: 48; size: 26; text: "\u2212"; enabled: modelData.left; onTapped: screen.app.refundStep(modelData.row, -1) }
                        Btn { width: 80; height: 48; size: 22; text: modelData.back; enabled: modelData.left; onTapped: screen.app.refundType(modelData.row) }
                        Btn { width: 64; height: 48; size: 26; text: "+"; enabled: modelData.left; onTapped: screen.app.refundStep(modelData.row, 1) }
                        Btn { width: 96; height: 48; text: "All"; enabled: modelData.left; onTapped: screen.app.refundLineAll(modelData.row) }
                    }
                }
            }
        }
        Row {
            x: 8; y: 560; spacing: 8
            Btn { width: screen.r.canReprint ? 194 : 296; height: 56; text: "Everything"; onTapped: screen.app.refundAll(true) }
            Btn { width: screen.r.canReprint ? 160 : 296; height: 56; text: "Clear"; onTapped: screen.app.refundAll(false) }
            Btn {
                visible: !!screen.r.canReprint
                width: 230; height: 56; size: 18
                text: screen.r.printing ? "Printing" : "Reprint receipt"
                enabled: !screen.r.printing
                onTapped: screen.app.refundReprint()
            }
        }
        Pager {
            x: 8; y: 622
            barHeight: 52
            visible: screen.mode === "sale" && screen.r.pages > 1
            page: screen.r.page || 0
            pages: screen.r.pages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Rectangle {
            x: 8; y: 682; width: 600; height: 76; radius: 8
            visible: !!screen.r.printerAlert || (screen.v.message === "" && !!screen.r.reprintStatus)
            color: screen.r.printerAlert ? "#fff8eb" : "#edf7ed"
            border.color: screen.r.printerAlert ? "#d9822b" : "#2e7d32"
            Label {
                x: 12; y: 6; width: 576; height: 64
                verticalAlignment: Text.AlignVCenter
                wrapMode: Text.WordWrap; maximumLineCount: 3; elide: Text.ElideRight
                font.pixelSize: 16; font.bold: true
                color: screen.r.printerAlert ? "#8a4b08" : "#1f5c24"
                text: screen.r.printerAlert || screen.r.reprintStatus || ""
            }
        }
        Label {
            x: 8; y: 688; width: 600; height: 70
            visible: !screen.r.printerAlert && screen.v.message !== ""
            wrapMode: Text.WordWrap; maximumLineCount: 3; elide: Text.ElideRight
            color: "#a3261b"; font.bold: true
            text: screen.v.message
        }
    }

    Item {
        visible: screen.typing
        Label { x: 16; y: 72; width: 580; elide: Text.ElideRight; font.pixelSize: 28; font.bold: true; text: screen.typing ? screen.r.typing.name : "" }
        Label { x: 16; y: 116; text: screen.typing ? screen.r.typing.ask : "" }
        Label { x: 16; y: 150; font.pixelSize: 48; text: screen.v.entry || "0" }
        Keypad { app: screen.app; x: 16; y: 224 }
        Btn { x: 16; y: 560; width: 160; height: 72; text: "Cancel"; onTapped: screen.app.refundTypeCancel() }
        Btn { x: 184; y: 560; width: 160; height: 72; primary: true; text: "Set"; enabled: screen.v.entry !== ""; reason: "Enter a quantity"; onTapped: screen.app.refundTyped() }
        Label { x: 16; y: 648; width: 580; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    // ----- the returned goods, to read back before confirming -----
    Item {
        visible: screen.mode === "review"
        Column {
            x: 16; y: 72; spacing: 10
            Label { font.pixelSize: 24; font.bold: true; text: "Coming back" }
            Repeater {
                model: screen.mode === "review" ? screen.r.returned : []
                Label { width: 580; elide: Text.ElideRight; text: modelData.quantity + " \u00d7 " + modelData.name + (modelData.restock ? "  (back into stock)" : "") }
            }
        }
        Pager {
            x: 8; y: 520
            visible: screen.mode === "review" && screen.r.reviewPages > 1
            page: screen.r.reviewPage || 0
            pages: screen.r.reviewPages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Label { x: 16; y: 592; width: 580; text: screen.mode === "review" ? "Reason: " + screen.r.reason : "" }
        Label { x: 16; y: 626; width: 580; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
        // Not where Review was, so a double tap cannot save a refund unread.
        Btn { x: 8; y: 688; width: 600; height: 72; primary: true; size: 22; text: "Confirm refund"; onTapped: screen.app.refundConfirm() }
    }

    // ----- what goes back to the customer -----
    Column {
        x: 624; y: 64; spacing: 8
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
