pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var r: screen.v.refund
    property string mode: screen.r.mode || ""
    property var given: screen.r.gives || []
    property bool brief: screen.given.length > 3  // on one line each, so that all of them fit
    property int fits: screen.mode === "sale" ? 7 : 20
    property bool typing: !!(screen.r.typing && screen.r.typing.name)
    Header { app: screen.app; title: screen.r.title || "Sales"; admin: true; bannerRight: screen.mode !== "list" ? 688 : 592 }
    // Not where Sales list is, so that a double tap on that one stays in the list.
    Btn { x: 600; y: 4; width: 88; height: 48; visible: screen.mode === "list"; text: "Admin"; onTapped: screen.app.go("admin") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }
    Btn {
        x: 696; y: 4; width: 144; height: 48
        visible: screen.mode !== "list"
        text: screen.mode === "review" ? "Change" : "Sales list"
        onTapped: screen.app.refundBack()
    }

    // ----- the list of past sales -----
    Item {
        visible: screen.mode === "list"
        Label { x: 16; y: 72; visible: screen.mode === "list" && screen.r.sales.length === 0; text: "No sales yet." }
        Column {
            x: 8; y: 64; spacing: 8
            Repeater {
                model: screen.mode === "list" ? screen.r.sales : []
                Btn {
                    required property var modelData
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
        Keypad { app: screen.app; x: 652; y: 176 }
        Btn { x: 652; y: 512; width: 328; height: 72; primary: true; text: "Open that sale"; enabled: screen.v.entry !== ""; onTapped: screen.app.refundOpenTyped() }
        Label { x: 652; y: 600; width: 360; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    // ----- choosing what came back -----
    Item {
        visible: screen.mode === "sale" && !screen.typing
        Column {
            x: 8; y: 64; spacing: 8
            Repeater {
                model: screen.mode === "sale" ? screen.r.rows : []
                Rectangle {
                    id: saleRow
                    required property var modelData
                    width: 600; height: 116; radius: 8; color: "white"; border.color: "#c3cad1"
                    Label { x: 12; y: 8; width: 440; elide: Text.ElideRight; font.bold: true; text: saleRow.modelData.name }
                    Label { x: 12; y: 35; width: 576; font.pixelSize: 16; color: "#4a545e"; text: saleRow.modelData.sold }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 10; font.pixelSize: 24; text: saleRow.modelData.amount }
                    Btn { x: 12; y: 60; width: 220; height: 48; visible: saleRow.modelData.counted; selected: saleRow.modelData.restock; text: saleRow.modelData.restock ? "Back into stock: yes" : "Back into stock: no"; onTapped: screen.app.refundRestock(saleRow.modelData.row) }
                    Row {
                        x: 260; y: 60; spacing: 8
                        Btn { width: 64; height: 48; size: 26; text: "\u2212"; enabled: saleRow.modelData.left; onTapped: screen.app.refundStep(saleRow.modelData.row, -1) }
                        Btn { width: 80; height: 48; size: 22; text: saleRow.modelData.back; enabled: saleRow.modelData.left; onTapped: screen.app.refundType(saleRow.modelData.row) }
                        Btn { width: 64; height: 48; size: 26; text: "+"; enabled: saleRow.modelData.left; onTapped: screen.app.refundStep(saleRow.modelData.row, 1) }
                        Btn { width: 96; height: 48; text: "All"; enabled: saleRow.modelData.left; onTapped: screen.app.refundLineAll(saleRow.modelData.row) }
                    }
                }
            }
        }
        Row {
            x: 8; y: 568; spacing: 8
            Btn { width: 296; height: 64; text: "Everything"; onTapped: screen.app.refundAll(true) }
            Btn { width: 296; height: 64; text: "Clear"; onTapped: screen.app.refundAll(false) }
        }
        Pager {
            x: 8; y: 640
            visible: screen.mode === "sale" && screen.r.pages > 1
            page: screen.r.page || 0
            pages: screen.r.pages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Label { x: 8; y: 704; width: 600; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    }

    Item {
        visible: screen.typing
        Label { x: 16; y: 72; width: 580; elide: Text.ElideRight; font.pixelSize: 28; font.bold: true; text: screen.typing ? screen.r.typing.name : "" }
        Label { x: 16; y: 116; text: screen.typing ? screen.r.typing.ask : "" }
        Label { x: 16; y: 150; font.pixelSize: 48; text: screen.v.entry || "0" }
        Keypad { app: screen.app; x: 16; y: 224 }
        Btn { x: 16; y: 560; width: 160; height: 72; text: "Cancel"; onTapped: screen.app.refundTypeCancel() }
        Btn { x: 184; y: 560; width: 160; height: 72; primary: true; text: "Set"; enabled: screen.v.entry !== ""; onTapped: screen.app.refundTyped() }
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
                Label { required property var modelData; width: 580; elide: Text.ElideRight; text: modelData.quantity + " \u00d7 " + modelData.name + (modelData.restock ? "  (back into stock)" : "") }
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
                id: giveRow
                required property var modelData
                Label { font.pixelSize: 36; font.bold: true; text: giveRow.modelData.amount }
                Label { width: 392; wrapMode: Text.WordWrap; text: giveRow.modelData.label }
            }
        }
        Column {
            spacing: 4
            visible: screen.brief
            Repeater {
                model: screen.brief ? screen.given.slice(0, screen.fits) : []
                Item {
                    id: briefRow
                    required property var modelData
                    width: 392; height: 24
                    Label { width: 104; font.pixelSize: 20; font.bold: true; text: briefRow.modelData.amount }
                    Label { x: 112; width: 280; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 16; text: briefRow.modelData.label }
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
                Btn { required property int index; required property var modelData; width: 192; height: 48; size: 16; selected: screen.r.choice === index; text: modelData; onTapped: screen.app.refundChoose(index) }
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
            Btn { required property var modelData; width: 192; height: 52; size: 16; selected: screen.r.reason === modelData; text: modelData; onTapped: screen.app.refundReason(modelData) }
        }
    }
    Btn { x: 624; y: 688; width: 392; height: 72; primary: true; size: 22; visible: screen.mode === "sale" && !screen.typing; text: screen.r.reason ? "Review" : "Choose a reason"; enabled: !!screen.r.ready; onTapped: screen.app.refundReview() }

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
                id: doneGiveRow
                required property var modelData
                anchors.horizontalCenter: parent.horizontalCenter
                columns: screen.brief ? 2 : 1
                columnSpacing: 16
                horizontalItemAlignment: Grid.AlignHCenter
                verticalItemAlignment: Grid.AlignVCenter
                Label { font.pixelSize: screen.brief ? 28 : 56; font.bold: true; text: doneGiveRow.modelData.amount }
                Label { text: doneGiveRow.modelData.label }
            }
        }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: !!screen.r.forfeited; text: "Customer gave up " + (screen.r.forfeited || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: !!screen.r.openByKey; font.pixelSize: 24; font.bold: true; text: "Open the drawer with its key." }
        Message { id: doneMessage; app: screen.app; anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && doneMessage.text !== ""; width: 800; horizontalAlignment: Text.AlignHCenter }
        Btn { anchors.horizontalCenter: parent.horizontalCenter; width: 328; height: 72; primary: true; text: "Done"; onTapped: screen.app.refundBack() }
    }
}
