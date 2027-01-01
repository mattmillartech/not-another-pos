pragma ComponentBehavior: Bound
import QtQuick

// Invoices still owed, overdue, and paid. One tapped shows in full, with itemized payments and part-payment entry.
Item {
    required property Controller app
    id: screen
    property var i: screen.app.invoices.view
    property var st: screen.app.status
    property string mode: i.mode || ""
    property var one: i.one || ({})
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Invoices"
        backText: screen.mode === "done" ? "" : screen.mode === "pay" || screen.mode === "undo" ? "Invoices" : "Admin"
        onBack: screen.mode === "pay" || screen.mode === "undo" ? screen.app.invoices.invoiceCancel() : screen.app.go("admin_home")
    }

    // ----- the lists -----
    Item {
        visible: screen.mode === "list"
        Row {
            x: 8; y: 64; spacing: 9
            Repeater {
                model: screen.i.tabs || []
                Btn {
                    required property var modelData
                    required property int index
                    width: 194; height: 48; size: 17
                    selected: (screen.i.tab || "unpaid") === ((screen.i.tabKeys || [])[index] || "")
                    text: modelData
                    onTapped: screen.app.invoices.invoicesTab((screen.i.tabKeys || [])[index] || "unpaid")
                }
            }
        }
        DateFilterBar {
            x: 8; y: 120
            datePreset: screen.i.datePreset || "all"
            actionSelected: !!(screen.i.query)
            actionText: screen.i.query ? screen.i.query : "Search"
            filtered: !!(screen.i.filtered)
            onPresetSelected: function(key) { screen.app.invoices.invoicesDatePreset(key) }
            onActionTapped: screen.app.invoices.invoicesSearch()
            onResetTapped: screen.app.invoices.invoicesResetFilters()
        }
        Rectangle {
            x: 624; y: 64; width: 392; height: 64; radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.border
            Label { x: 14; y: 8; font.pixelSize: 17; font.bold: true; text: "Owed in all" }
            Label { anchors.right: parent.right; anchors.rightMargin: 14; y: 5; font.pixelSize: Theme.fontTitle; font.bold: true; text: screen.i.totalOwed || "" }
            Label { x: 14; y: 38; font.pixelSize: Theme.fontSm; font.bold: true; color: screen.i.hasOverdue ? Theme.danger : Theme.textMuted; text: "Overdue" }
            Label { anchors.right: parent.right; anchors.rightMargin: 14; y: 37; font.pixelSize: Theme.fontBodySm; font.bold: true; color: screen.i.hasOverdue ? Theme.danger : Theme.textMuted; text: screen.i.totalOverdue || (screen.app.currency && screen.app.currency.zero) || "" }
        }
        Label {
            x: 16; y: 184
            visible: (screen.i.rows || []).length === 0
            text: screen.i.filtered ? "No matching invoices." : (screen.i.tab === "overdue" ? "No overdue invoices." : (screen.i.owed ? "Nobody owes anything on an invoice." : "No invoice has been paid yet."))
        }
        Column {
            x: 8; y: 176; spacing: 6
            Repeater {
                model: screen.i.rows || []
                ListRow {
                    id: delegateItem
                    required property var modelData
                    width: 600; height: 80; clip: true
                    selected: !!modelData.on
                    accessibleName: (delegateItem.modelData.customer || "")
                        + (delegateItem.modelData.amount ? ", " + delegateItem.modelData.amount : "")
                        + (delegateItem.modelData.state ? ", " + delegateItem.modelData.state : "")
                    onTapped: screen.app.invoices.invoiceLook(delegateItem.modelData.on ? 0 : delegateItem.modelData.id)
                    Label { id: who; x: 12; y: 6; width: 416; wrapMode: Text.Wrap; maximumLineCount: 2; lineHeight: 0.92; font.pixelSize: 17; font.bold: true; text: delegateItem.modelData.customer }
                    Label { x: 12; y: who.lineCount > 1 ? 42 : 30; width: 416; elide: Text.ElideRight; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: delegateItem.modelData.detail }
                    Label {
                        visible: !!delegateItem.modelData.dueText
                        x: 12; y: who.lineCount > 1 ? 60 : 52; width: 416; elide: Text.ElideRight
                        font.pixelSize: Theme.fontSm; font.bold: !!delegateItem.modelData.overdue
                        color: delegateItem.modelData.overdue ? Theme.danger : Theme.textMuted
                        text: delegateItem.modelData.dueText || ""
                    }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 12; font.pixelSize: Theme.fontLg; font.bold: true; text: delegateItem.modelData.amount }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 42; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: delegateItem.modelData.state }
                }
            }
        }
        Pager {
            x: 8; y: 696; barHeight: 64
            prevText: "Newer"
            nextText: "Older"
            page: screen.i.page || 0
            pages: screen.i.pages || 1
            onTurned: function(delta) { screen.app.invoices.invoicesTurn(delta) }
        }
    }

    // ----- one invoice -----
    // Which of an invoice's two halves the list shows, and the page of its payments.
    readonly property int oneNumber: one.number || 0
    property bool showDetails: false
    property int paymentsPage: 0
    onOneNumberChanged: { showDetails = false; paymentsPage = 0; detailArea.resetScroll() }
    onModeChanged: detailArea.resetScroll()
    onShowDetailsChanged: detailArea.resetScroll()
    onCustomKeysChanged: detailArea.resetScroll()
    readonly property bool hasPayments: (one.paymentCount || 0) > 0
    readonly property bool customKeys: mode === "pay" && !!i.customAmount
    readonly property real keypadY: Math.max(328, Math.min(400, 80 + detail.implicitHeight + 12))
    TouchScrollArea {
        id: detailArea
        flickableObjectName: "invoiceDetailFlickable"
        thumbObjectName: "invoiceDetailScrollThumb"
        x: screen.mode === "list" ? 624 : 24
        y: screen.mode === "list" ? 136 : 80
        width: screen.mode === "list" ? 392 : 560
        height: screen.mode === "list" ? ((screen.one.canPay ? 544 : 616) - 136) : (screen.customKeys ? (screen.keypadY - 12 - 80) : (616 - 80))
        showLocalControls: true
        controlHeight: 48
        controlTopMargin: 6
        thumbWidth: 6
        thumbRightMargin: 0
        thumbTrackPadding: 4
        viewportRightPadding: overflowing ? 10 : 0
        contentHeight: detail.implicitHeight
        visible: !!screen.one.title && screen.mode !== "done"
        Column {
            id: detail
            width: detailArea.viewport.width
            spacing: 6
            Label { width: parent.width; wrapMode: Text.Wrap; maximumLineCount: 2; font.pixelSize: Theme.fontTitle; font.bold: true; text: screen.one.title || "" }
            Label { width: parent.width; font.pixelSize: Theme.fontDisplaySm; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 18; font.bold: true; text: (screen.one.amount || "") + "  " + (screen.one.label || "") }
            Label {
                width: parent.width
                visible: !!(screen.one.subtitle)
                wrapMode: Text.WordWrap; maximumLineCount: 2; font.pixelSize: Theme.fontSm
                font.bold: !!(screen.one.overdue)
                color: screen.one.overdue ? Theme.danger : Theme.textMuted
                text: screen.one.subtitle || ""
            }
            // Both do not fit above the receipt buttons, so the list shows one of them at a time.
            Row {
                spacing: 8
                visible: screen.mode === "list" && screen.hasPayments
                Btn { width: (detail.width - 8) / 2; height: 48; size: Theme.fontBodySm; selected: !screen.showDetails; text: "Payments (" + (screen.one.paymentCount || 0) + ")"; onTapped: screen.showDetails = false }
                Btn { width: (detail.width - 8) / 2; height: 48; size: Theme.fontBodySm; selected: screen.showDetails; text: "Details"; onTapped: screen.showDetails = true }
            }
            Repeater {
                model: screen.mode === "list" && screen.hasPayments && !screen.showDetails ? [] : screen.one.rows || []
                Item {
                    id: detailRow
                    required property var modelData
                    width: detail.width
                    height: said.height
                    Label { width: 112; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: detailRow.modelData.label }
                    Label { id: said; x: 116; width: parent.width - 116; font.pixelSize: Theme.fontBodySm; wrapMode: Text.WordWrap; maximumLineCount: 2; text: detailRow.modelData.text }
                }
            }
            Label { width: parent.width; visible: !!screen.one.stands; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: screen.one.stands || "" }
            // As many payments as fit above what is below, a page at a time.
            Column {
                id: payments
                width: parent.width
                spacing: 8
                visible: screen.hasPayments && !screen.customKeys && !(screen.mode === "list" && screen.showDetails)
                readonly property var all: screen.one.payments || []
                readonly property int rowHeight: 72
                readonly property int rowStep: rowHeight + spacing
                readonly property real room: detailArea.viewport.height - y
                readonly property int perPage: all.length * rowStep - spacing <= room ? Math.max(1, all.length) : Math.max(1, Math.floor((room - 48) / rowStep))
                readonly property int pages: Math.max(1, Math.ceil(all.length / perPage))
                readonly property int page: Math.min(screen.paymentsPage, pages - 1)
                Repeater {
                    model: payments.all.slice(payments.page * payments.perPage, (payments.page + 1) * payments.perPage)
                    Rectangle {
                        id: paymentRow
                        required property var modelData
                        width: payments.width; height: payments.rowHeight; radius: 6
                        color: Theme.surfaceMuted; border.color: Theme.borderSubtle
                        Label {
                            x: 10; anchors.verticalCenter: parent.verticalCenter
                            width: parent.width - (screen.mode === "list" && paymentRow.modelData.canUndo ? 100 : 20)
                            wrapMode: Text.WordWrap; maximumLineCount: 3; elide: Text.ElideRight; font.pixelSize: Theme.fontSm
                            text: paymentRow.modelData.summary
                        }
                        Btn {
                            anchors.right: parent.right; anchors.rightMargin: 4; anchors.verticalCenter: parent.verticalCenter
                            width: 80; height: 48; size: Theme.fontBodySm; danger: true
                            visible: screen.mode === "list" && !!paymentRow.modelData.canUndo
                            text: "Undo"
                            onTapped: screen.app.invoices.invoiceUndoPayment(paymentRow.modelData.id)
                        }
                    }
                }
                Pager {
                    visible: payments.pages > 1
                    barHeight: 48; buttonWidth: 120; labelWidth: 136
                    page: payments.page
                    pages: payments.pages
                    onTurned: function(delta) { screen.paymentsPage = payments.page + delta }
                }
            }
        }
    }
    Row {
        x: 624; y: screen.one.canPay ? 552 : 624; spacing: 8
        visible: screen.mode === "list" && !!(screen.i.canViewReceipt)
        Btn {
            width: screen.i.canReprint ? 192 : 392; height: 56
            text: "View receipt"
            onTapped: screen.app.invoices.invoiceViewReceipt()
        }
        Btn {
            visible: !!(screen.i.canReprint)
            width: 192; height: 56
            enabled: !screen.i.printing
            text: screen.i.printing ? "Printing" : "Reprint receipt"
            onTapped: screen.app.invoices.invoiceReprint()
        }
    }
    Btn { x: 624; y: 616; width: 392; height: 64; visible: screen.mode === "list" && !!screen.one.canPay; primary: true; size: 22; text: "Record payment"; onTapped: screen.app.invoices.invoicePay() }
    Label {
        x: 624; y: 688; width: 392; visible: screen.mode === "list"; wrapMode: Text.WordWrap; font.bold: true
        color: (!screen.i.printerAlert && !screen.st.message && !!screen.i.reprintStatus) ? Theme.successText : Theme.danger
        text: screen.i.printerAlert || screen.st.message || screen.i.reprintStatus || ""
    }

    // ----- custom amount keypad (left side in pay mode) -----
    Keypad {
        app: screen.app
        x: 24; y: screen.keypadY
        keyWidth: 120; spacing: 8
        keyHeight: Math.max(48, Math.min(62, Math.floor((616 - y - 24) / 4)))
        visible: screen.customKeys
        allowDecimal: !!(screen.app.currency && screen.app.currency.allowDecimal)
        keyHandler: function(k) { screen.app.invoices.invoiceAmountKey(k) }
    }

    // ----- how it was paid -----
    Column {
        x: 624; y: 72; spacing: 8
        visible: screen.mode === "pay"
        Label { font.pixelSize: Theme.fontLg; font.bold: true; text: "How was it paid?" }
        Grid {
            columns: 2; spacing: 8
            Repeater {
                model: screen.i.ways || []
                Btn { required property var modelData; width: 192; height: 60; size: 19; selected: modelData.on; text: modelData.name; onTapped: screen.app.invoices.invoiceWay(modelData.name) }
            }
        }
        Label { font.pixelSize: Theme.fontMd; font.bold: true; text: "Payment amount" }
        ValueBox { width: 392; height: 48; size: 26; bold: true; text: screen.i.amount || (screen.app.currency && screen.app.currency.zero) || "" }
        Row {
            spacing: 8
            Btn { width: 126; height: 48; size: 15; selected: screen.i.amountPreset === "full"; text: "Full " + (screen.i.fullAmount || ""); onTapped: screen.app.invoices.invoiceAmountPreset("full") }
            Btn { width: 125; height: 48; size: 15; enabled: !!(screen.i.canHalf); selected: screen.i.amountPreset === "half"; text: screen.i.canHalf ? "Half " + (screen.i.halfAmount || "") : "Half"; onTapped: screen.app.invoices.invoiceAmountPreset("half") }
            Btn { width: 125; height: 48; size: 15; selected: !!(screen.i.customAmount); text: "Custom"; onTapped: screen.app.invoices.invoiceAmountPreset("custom") }
        }
        Btn { width: 392; height: 48; size: 16; selected: !!screen.i.note; text: screen.i.note ? "Note: " + screen.i.note : "Add a note, such as a cheque number"; onTapped: screen.app.invoices.invoicePaymentNote() }
        Label {
            width: 392; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontTitle; font.bold: true
            color: screen.i.amountProblem ? Theme.danger : Theme.textPrimary
            text: screen.i.amountProblem || screen.i.take || ""
        }
        Label { width: 392; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: "Partial payments stay open until the balance reaches " + ((screen.app.currency && screen.app.currency.zero) || "") + ". Only cash goes into the drawer." }
    }

    // ----- why it was not -----
    Column {
        x: 624; y: 80; spacing: 8
        visible: screen.mode === "undo"
        Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: "Why undo this payment?" }
        Label { width: 392; visible: !!(screen.i.undoSummary); wrapMode: Text.WordWrap; font.pixelSize: Theme.fontBodySm; font.bold: true; color: Theme.selected; text: screen.i.undoSummary || "" }
        ReasonPicker {
            reasons: screen.i.reasons
            reason: screen.i.reason || ""
            onReasonPicked: function(value) { screen.app.invoices.invoiceReason(value) }
            onCustomTapped: screen.app.invoices.invoiceTypeReason()
        }
        Label { width: 392; wrapMode: Text.WordWrap; text: "The payment stays on record, with an entry that undoes it, and its amount is owed again." }
    }
    Label { x: 24; y: 624; width: 976; visible: screen.mode === "pay" || screen.mode === "undo"; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.st.message }
    // Not where Record payment was, so a double tap records nothing.
    Btn { x: 8; y: 688; width: 160; height: 72; visible: screen.mode === "pay" || screen.mode === "undo"; text: "Cancel"; onTapped: screen.app.invoices.invoiceCancel() }
    Btn { x: 176; y: 688; width: 440; height: 72; visible: screen.mode === "pay" || screen.mode === "undo"; primary: screen.mode === "pay"; danger: screen.mode === "undo"; size: 22; enabled: !!screen.i.ready; text: screen.mode === "undo" ? (screen.i.ready ? "Undo payment" : "Choose a reason") : (screen.i.ready ? "Record " + (screen.i.amount || "") + " by " + screen.i.way.toLowerCase().replace("another way", "other means") : (!screen.i.way ? "Choose how" : "Enter a valid amount")); onTapped: screen.app.invoices.invoiceConfirm() }

    // ----- recorded -----
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 140; spacing: 20
        visible: screen.mode === "done"
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontDisplaySm; font.bold: true; text: screen.i.done && screen.i.done.title || "" }
        Label { width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; maximumLineCount: 2; font.pixelSize: Theme.fontHeading; text: screen.i.done && screen.i.done.customer || "" }
        Label { width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontH2; font.bold: true; text: screen.i.done && screen.i.done["do"] || "" }
        Label { visible: !!(screen.i.done && screen.i.done.drawer); anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontLg; text: screen.i.done && screen.i.done.drawer || "" }
        Label {
            width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.bold: true
            visible: !!(screen.i.printerAlert || screen.st.message || screen.i.reprintStatus)
            color: (!screen.i.printerAlert && !screen.st.message && !!screen.i.reprintStatus) ? Theme.successText : Theme.danger
            text: screen.i.printerAlert || screen.st.message || screen.i.reprintStatus || ""
        }
    }
    Row {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 560; spacing: 16
        visible: screen.mode === "done"
        Btn {
            visible: !!(screen.i.canViewReceipt)
            width: 220; height: 72; size: 20
            text: "View receipt"
            onTapped: screen.app.invoices.invoiceViewReceipt()
        }
        Btn {
            visible: !!(screen.i.canReprint)
            width: 220; height: 72; size: 20
            enabled: !screen.i.printing
            text: screen.i.printing ? "Printing" : "Reprint receipt"
            onTapped: screen.app.invoices.invoiceReprint()
        }
        Btn {
            width: 280; height: 72; primary: true; size: 22
            text: "Done"
            onTapped: screen.app.invoices.invoiceDone()
        }
    }
}
