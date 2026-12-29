pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: screen
    property var v: screen.app.view
    property var r: v.refund
    property string mode: r.mode || ""
    property var given: r.gives || []
    property bool brief: given.length > (r.storeCreditEligible ? 2 : 3)  // on one line each, so that all of them fit
    property int fits: mode === "sale" ? (r.storeCreditEligible && r.saleNote ? 5 : 7) : 20  // a note takes two rows
    property bool typing: !!(r.typing && r.typing.name)
    property var pastRefunds: r.pastRefunds || []
    property bool hasPastRefunds: pastRefunds.length > 0
    property bool choosingSlip: false
    onModeChanged: choosingSlip = false
    onVisibleChanged: choosingSlip = false
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: screen.r.title || "Sales & refunds"
        backText: screen.mode === "list" ? "Admin" : screen.mode === "sale" ? (screen.r.fromCustomers ? "Customers" : "Sales list") : screen.mode === "review" ? "Sale " + screen.r.sale : ""
        onBack: screen.mode === "list" ? screen.app.go("admin_home") : screen.app.refundBack()
    }

    // ----- the list of past sales -----
    Item {
        visible: screen.mode === "list"
        DateFilterBar {
            x: 8; y: 64
            datePreset: screen.r.datePreset || "all"
            actionSelected: !!(screen.r.query)
            actionText: screen.r.query ? screen.r.query : "Search"
            filtered: !!(screen.r.filtered)
            onPresetSelected: function(key) { screen.app.refundDatePreset(key) }
            onActionTapped: screen.app.refundSearch()
            onResetTapped: screen.app.refundResetFilters()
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
                    required property var modelData
                    width: 600; height: 64
                    text: "Sale " + modelData.number + "   " + modelData.when + "   " + modelData.clerk + "   " + modelData.total + (modelData.refunded ? "   (has a refund)" : "") + (modelData.corrected ? "   (corrected)" : "")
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
        Label { x: 652; y: 112; font.pixelSize: Theme.fontDisplayMd; text: screen.v.entry || "-" }
        Keypad { app: screen.app; x: 652; y: 176; allowDecimal: false }
        Btn { x: 652; y: 512; width: 328; height: 72; primary: true; text: "Open that sale"; enabled: screen.v.entry !== ""; reason: "Enter receipt number"; onTapped: screen.app.refundOpenTyped() }
        Label { x: 652; y: 600; width: 360; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.v.message }
    }

    // ----- choosing what came back -----
    Item {
        visible: screen.mode === "sale" && !screen.typing
        Column {
            x: 8; y: 64; spacing: 8
            Repeater {
                model: screen.mode === "sale" ? screen.r.rows : []
                Rectangle {
                    id: delegateItem
                    required property var modelData
                    width: 600; height: 116; radius: Theme.radiusMd; color: Theme.surface; border.color: Theme.borderSubtle
                    Label { x: 12; y: 8; width: 440; elide: Text.ElideRight; font.bold: true; text: delegateItem.modelData.name }
                    Label { x: 12; y: 35; width: 576; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: delegateItem.modelData.note ? delegateItem.modelData.sold + " \u00b7 Note: " + delegateItem.modelData.note : delegateItem.modelData.sold }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 10; font.pixelSize: Theme.fontHeading; text: delegateItem.modelData.amount }
                    Btn { x: 12; y: 60; width: 220; height: 48; visible: delegateItem.modelData.counted; selected: delegateItem.modelData.restock; text: delegateItem.modelData.restock ? "Back into stock: yes" : "Back into stock: no"; onTapped: screen.app.refundRestock(delegateItem.modelData.row) }
                    Row {
                        x: 260; y: 60; spacing: 8
                        Btn { width: 64; height: 48; size: 26; text: "\u2212"; enabled: delegateItem.modelData.left; onTapped: screen.app.refundStep(delegateItem.modelData.row, -1) }
                        Btn { width: 80; height: 48; size: 22; text: delegateItem.modelData.back; enabled: delegateItem.modelData.left; onTapped: screen.app.refundType(delegateItem.modelData.row) }
                        Btn { width: 64; height: 48; size: 26; text: "+"; enabled: delegateItem.modelData.left; onTapped: screen.app.refundStep(delegateItem.modelData.row, 1) }
                        Btn { width: 96; height: 48; text: "All"; enabled: delegateItem.modelData.left; onTapped: screen.app.refundLineAll(delegateItem.modelData.row) }
                    }
                }
            }
        }
        Row {
            id: actions
            x: 8; y: 568; spacing: 8
            property int count: 3 + (screen.r.canReprint && screen.hasPastRefunds ? 1 : 0) + (screen.r.showCorrect ? 1 : 0)
            property int each: (600 - 8 * (count - 1)) / count
            Btn { width: actions.each; height: 64; size: actions.count > 4 ? 16 : 18; text: "Everything"; onTapped: screen.app.refundAll(true) }
            Btn { width: actions.each; height: 64; size: actions.count > 4 ? 16 : 18; text: "Clear"; onTapped: screen.app.refundAll(false) }
            Btn {
                width: actions.each; height: 64
                size: 16
                text: "Receipt"
                onTapped: screen.app.refundViewReceipt()
            }
            Btn {
                visible: !!(screen.r.canReprint && screen.hasPastRefunds)
                width: actions.each; height: 64
                size: 16
                enabled: !screen.r.printing
                text: screen.r.printing ? "Printing" : "Reprint refund"
                onTapped: screen.pastRefunds.length > 1 ? screen.choosingSlip = true : screen.app.refundReprintSlip(screen.pastRefunds[0].id)
            }
            Btn {
                visible: !!(screen.r.showCorrect)
                width: actions.each; height: 64
                size: 16
                enabled: !!(screen.r.canCorrect)
                reason: screen.r.correctReason || ""
                text: "Correct payment"
                onTapped: screen.app.correctionOpen()
            }
        }
        Pager {
            x: 8; y: 640
            visible: screen.mode === "sale" && screen.r.pages > 1
            page: screen.r.page || 0
            pages: screen.r.pages || 1
            onTurned: function(delta) { screen.app.refundTurn(delta) }
        }
        Label {
            x: 8; y: 704; width: 600; wrapMode: Text.WordWrap; font.bold: true
            color: (!screen.r.printerAlert && !screen.v.message && !!screen.r.reprintStatus) ? Theme.successText : Theme.danger
            text: screen.r.printerAlert || screen.v.message || screen.r.reprintStatus || ""
        }
    }

    Item {
        visible: screen.typing
        Label { x: 16; y: 72; width: 580; elide: Text.ElideRight; font.pixelSize: Theme.fontH2; font.bold: true; text: screen.typing ? screen.r.typing.name : "" }
        Label { x: 16; y: 116; text: screen.typing ? screen.r.typing.ask : "" }
        Label { x: 16; y: 150; font.pixelSize: Theme.fontDisplayLg; text: screen.v.entry || "0" }
        Keypad { app: screen.app; x: 16; y: 224; allowDecimal: !!(screen.typing && screen.r.typing.allowDecimal) }
        Btn { x: 16; y: 560; width: 160; height: 72; text: "Cancel"; onTapped: screen.app.refundTypeCancel() }
        Btn { x: 184; y: 560; width: 160; height: 72; primary: true; text: "Set"; enabled: screen.v.entry !== ""; reason: "Enter a quantity"; onTapped: screen.app.refundTyped() }
        Label { x: 16; y: 648; width: 580; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.v.message }
    }

    // ----- the returned goods, to read back before confirming -----
    Item {
        visible: screen.mode === "review"
        Column {
            x: 16; y: 72; spacing: 10
            Label { font.pixelSize: Theme.fontHeading; font.bold: true; text: "Coming back" }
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
        Label { x: 16; y: 626; width: 580; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.v.message }
        // Not where Review was, so a double tap cannot save a refund unread.
        Btn { x: 8; y: 688; width: 600; height: 72; primary: true; size: 22; text: "Confirm refund"; onTapped: screen.app.refundConfirm() }
    }

    // ----- what goes back to the customer -----
    Column {
        x: 624; y: 64; spacing: 8
        visible: (screen.mode === "sale" && !screen.typing) || screen.mode === "review"
        Label { width: 392; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; color: Theme.textMuted; text: screen.r.paid || "" }
        Label { visible: !!screen.r.saleNote; width: 392; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: screen.r.saleNote ? "Note: " + screen.r.saleNote : "" }
        Label { font.pixelSize: Theme.fontHeading; text: "Give back" }
        Label { visible: !screen.r.gives || screen.r.gives.length === 0; font.pixelSize: Theme.fontDisplayLg; font.bold: true; text: "$0.00" }
        Repeater {
            model: screen.brief ? [] : screen.given
            Column {
                id: delegateItem2
                required property var modelData
                Label { font.pixelSize: Theme.fontDisplaySm; font.bold: true; text: delegateItem2.modelData.amount }
                Label { width: 392; wrapMode: Text.WordWrap; text: delegateItem2.modelData.label }
            }
        }
        Column {
            spacing: 4
            visible: screen.brief
            Repeater {
                model: screen.brief ? screen.given.slice(0, screen.fits) : []
                Item {
                    id: delegateItem3
                    required property var modelData
                    width: 392; height: 24
                    Label { width: 104; font.pixelSize: Theme.fontLg; font.bold: true; text: delegateItem3.modelData.amount }
                    Label { x: 112; width: 280; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontMd; text: delegateItem3.modelData.label }
                }
            }
            Label { visible: screen.given.length > screen.fits; font.pixelSize: Theme.fontMd; text: "and " + (screen.given.length - screen.fits) + " more, listed on the review" }
        }
        Label { visible: !!screen.r.forfeited; width: 392; wrapMode: Text.WordWrap; color: Theme.danger; text: "Customer gives up " + (screen.r.forfeited || "") }
        Label { visible: !!screen.r.problem; width: 392; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.r.problem || "" }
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
                Btn { required property var modelData; required property int index; width: 192; height: 48; size: 16; selected: screen.r.choice === index; text: modelData; onTapped: screen.app.refundChoose(index) }
            }
        }
        Btn { width: 392; height: 48; visible: !!screen.r.cardPaid; selected: !!screen.r.cashInstead; text: screen.r.cashInsteadText || ""; onTapped: screen.app.refundCashInstead() }
        Btn {
            objectName: "refundStoreCreditBtn"
            width: 392; height: 48
            visible: !!screen.r.storeCreditEligible
            selected: !!screen.r.storeCredit
            text: screen.r.storeCredit ? "Refund to store credit: yes" : "Refund to store credit: no"
            onTapped: screen.app.refundStoreCredit()
        }
        Row {
            spacing: 8
            visible: !!screen.r.storeCredit
            Btn {
                width: 280; height: 48; size: 15
                text: "Code: " + (screen.r.storeCreditCode || "Enter code")
                onTapped: screen.app.refundStoreCreditEnterCode()
            }
            Btn {
                width: 104; height: 48; size: 15
                text: "New code"
                onTapped: screen.app.refundStoreCreditNewCode()
            }
        }
        Label {
            visible: !!screen.r.storeCredit && !!screen.r.storeCreditNote
            width: 392; elide: Text.ElideRight
            font.pixelSize: Theme.fontSm; color: Theme.primary
            text: screen.r.storeCreditNote || ""
        }
        Label { color: Theme.textMuted; text: "Customer keeps " + (screen.r.keep || "") + " of goods" }
    }
    Grid {
        x: 624; y: 564; columns: 2; spacing: 8
        visible: screen.mode === "sale" && !screen.typing
        Repeater {
            model: screen.mode === "sale" ? screen.r.reasons : []
            Btn { required property var modelData; width: 192; height: 52; size: 16; selected: screen.r.reason === modelData; text: modelData; onTapped: screen.app.refundReason(modelData) }
        }
    }
    Btn { x: 624; y: 688; width: 392; height: 72; primary: true; size: 22; visible: screen.mode === "sale" && !screen.typing; text: screen.r.reason ? "Review" : "Choose a reason"; enabled: !!screen.r.ready; reason: screen.r.reason ? "Select items first" : ""; onTapped: screen.app.refundReview() }

    // ----- saved -----
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 72; spacing: 12
        visible: screen.mode === "done"
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontH1; font.bold: true; text: "Refund saved. Give back:" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && screen.r.gives.length === 0; font.pixelSize: Theme.fontDisplayXl; font.bold: true; text: "$0.00" }
        Repeater {
            model: screen.mode === "done" ? screen.given : []
            Grid {
                id: delegateItem4
                required property var modelData
                anchors.horizontalCenter: parent.horizontalCenter
                columns: screen.brief ? 2 : 1
                columnSpacing: 16
                horizontalItemAlignment: Grid.AlignHCenter
                verticalItemAlignment: Grid.AlignVCenter
                Label { font.pixelSize: screen.brief ? Theme.fontH2 : Theme.fontDisplayXl; font.bold: true; text: delegateItem4.modelData.amount }
                Label { text: delegateItem4.modelData.label }
            }
        }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: !!screen.r.forfeited; text: "Customer gave up " + (screen.r.forfeited || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; visible: !!screen.r.openByKey; font.pixelSize: Theme.fontHeading; font.bold: true; text: "Open the drawer with its key." }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: refundPrinterBanner.height + 20
            visible: !!(screen.r.printerAlert || screen.r.reprintStatus)
            radius: Theme.radiusMd
            color: screen.r.printerAlert ? Theme.warningSurface : Theme.successSurface
            border.color: screen.r.printerAlert ? Theme.warningBorder : Theme.successBorder
            Column {
                id: refundPrinterBanner
                x: 16; y: 10; width: 688; spacing: 4
                Label {
                    visible: !!screen.r.printerAlert
                    width: 688
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.warningText
                    text: screen.r.printerAlert || ""
                }
                Label {
                    visible: !!screen.r.reprintStatus
                    width: 688
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.successText
                    text: screen.r.reprintStatus || ""
                }
            }
        }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: refundSummaryLines.height + 20
            visible: !screen.brief && !!(screen.r.doneLines && screen.r.doneLines.length > 0)
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            Column {
                id: refundSummaryLines
                x: 16; y: 10; width: 688; spacing: 6
                Repeater {
                    model: screen.r.doneLines || []
                    Label { required property var modelData; width: 688; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; color: Theme.textPrimary; text: modelData }
                }
                Label { visible: !!screen.r.doneMore; width: 688; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.textPrimary; text: screen.r.doneMore || "" }
                Label { visible: !!screen.r.doneSummary; width: 688; elide: Text.ElideRight; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: screen.r.doneSummary || "" }
            }
        }
        Message { app: screen.app; anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && text !== ""; width: 800; horizontalAlignment: Text.AlignHCenter }
        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            spacing: 16
            Btn {
                visible: !!screen.r.canReprint
                width: 300
                height: 76
                size: 20
                enabled: !screen.r.printing
                text: screen.r.printing ? "Printing" : "Reprint refund receipt"
                onTapped: screen.app.refundReprintSlip(screen.r.refundId || 0)
            }
            Btn {
                width: screen.r.canReprint ? 300 : 328
                height: 76
                primary: true
                size: 22
                text: "Done"
                onTapped: screen.app.refundBack()
            }
        }
    }

    // Which of this sale's refunds to print again, when there is more than one.
    Rectangle {
        visible: screen.choosingSlip && screen.mode === "sale"
        y: 64; width: 1024; height: 704
        color: Theme.surface
        MouseArea { anchors.fill: parent }
        Column {
            x: 16; y: 16; spacing: 12
            Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: "Which refund slip?" }
            Grid {
                columns: 4; spacing: 8
                Repeater {
                    model: screen.choosingSlip ? screen.pastRefunds : []
                    Btn {
                        required property var modelData
                        width: 240; height: 64
                        text: "Refund #" + modelData.id
                        onTapped: { screen.choosingSlip = false; screen.app.refundReprintSlip(modelData.id) }
                    }
                }
            }
            Btn { width: 240; height: 64; text: "Cancel"; onTapped: screen.choosingSlip = false }
        }
    }
}
