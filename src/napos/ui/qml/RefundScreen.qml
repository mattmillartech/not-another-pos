pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: screen
    property var st: screen.app.status
    property var r: screen.app.refunds.view
    property string mode: r.mode || ""
    property var given: r.gives || []
    property bool brief: given.length > (r.storeCreditEligible ? 2 : 3)  // on one line each, so that all of them fit
    readonly property bool doneBrief: given.length > 3  // done screen has no store-credit controls; keep 3-tender details full
    property int fits: mode === "sale" ? (r.storeCreditEligible && r.saleNote ? 5 : 7) : 20  // a note takes two rows
    property bool typing: !!(r.typing && r.typing.name)
    property var pastRefunds: r.pastRefunds || []
    property bool hasPastRefunds: pastRefunds.length > 0
    property bool choosingSlip: false
    property int slipPage: 0
    readonly property int slipsPerPage: 5
    readonly property int slipPages: Math.max(1, Math.ceil(pastRefunds.length / slipsPerPage))
    property bool filtersOpen: false
    property string filterPicker: ""
    property int filterPickerPage: 0
    readonly property int filterPickerPerPage: 10
    readonly property var activeFilters: r.activeFilters || []
    readonly property var filterState: r.filters || ({})
    readonly property var clerkOptions: r.clerkOptions || []
    readonly property var paymentOptions: r.paymentOptions || []
    readonly property int filterPickerCount: filterPicker === "clerk" ? clerkOptions.length : (filterPicker === "method" ? paymentOptions.length : 0)
    readonly property int filterPickerPages: Math.max(1, Math.ceil(filterPickerCount / filterPickerPerPage))
    readonly property int saleNumber: r.sale || 0
    readonly property int doneRefundId: r.refundId || 0
    onModeChanged: {
        choosingSlip = false
        slipPage = 0
        if (mode !== "list") {
            filtersOpen = false
            filterPicker = ""
            filterPickerPage = 0
        }
        summaryPane.resetScroll()
        doneScroll.resetScroll()
    }
    onVisibleChanged: {
        choosingSlip = false
        slipPage = 0
        if (!visible) {
            filtersOpen = false
            filterPicker = ""
            filterPickerPage = 0
        }
    }
    onSaleNumberChanged: { choosingSlip = false; slipPage = 0; summaryPane.resetScroll(); doneScroll.resetScroll() }
    onDoneRefundIdChanged: doneScroll.resetScroll()
    onPastRefundsChanged: if (slipPage >= slipPages) slipPage = 0
    onFilterPickerPagesChanged: if (filterPickerPage >= filterPickerPages) filterPickerPage = 0
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: !screen.r.clerkRefunds
        section: true
        exitShown: !screen.r.clerkRefunds
        title: screen.r.title || "Sales & refunds"
        backText: screen.mode === "list" ? (screen.r.clerkRefunds ? "Sale" : "Admin") : screen.mode === "sale" ? (screen.r.fromCustomers ? "Customers" : "Sales list") : screen.mode === "review" ? "Sale " + screen.r.sale : ""
        onBack: screen.mode === "list" ? screen.app.go(screen.r.clerkRefunds ? "sell" : "admin_home") : screen.app.refunds.refundBack()
    }

    // ----- the list of past sales -----
    Item {
        visible: screen.mode === "list"
        DateFilterBar {
            x: 8; y: 64
            presets: [["all", "All", 52], ["today", "Today", 72], ["yesterday", "Yesterday", 104], ["week", "7 days", 74]]
            datePreset: screen.r.datePreset || "all"
            actionObjectName: "refundFiltersBtn"
            actionWidth: 190
            actionSelected: (screen.r.searchFilterCount || 0) > 0
            actionText: (screen.r.searchFilterCount || 0) > 0
                ? "Search / Filters (" + screen.r.searchFilterCount + ")"
                : "Search / Filters"
            filtered: !!(screen.r.filtered)
            resetWidth: 68
            onPresetSelected: function(key) { screen.app.refunds.refundDatePreset(key) }
            onActionTapped: {
                screen.filterPicker = ""
                screen.filterPickerPage = 0
                screen.filtersOpen = true
            }
            onResetTapped: screen.app.refunds.refundResetFilters()
        }
        Item {
            id: filterSummaryRow
            x: 8; y: 118
            width: 600; height: 24
            Label {
                id: countLabel
                objectName: "refundCountLabel"
                anchors.left: parent.left
                anchors.verticalCenter: parent.verticalCenter
                font.pixelSize: Theme.fontMd; font.bold: true
                text: screen.r.countLabel || "0 sales"
            }
            Label {
                anchors.left: countLabel.right
                anchors.leftMargin: 12
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                horizontalAlignment: Text.AlignRight
                elide: Text.ElideRight
                font.pixelSize: Theme.fontSm; color: Theme.textMuted
                text: screen.activeFilters.length > 0
                    ? "All active filters combine (AND)"
                    : "Tap Search / Filters to narrow sales"
            }
        }
        Item {
            id: activeChipsStrip
            objectName: "refundActiveFilterChips"
            x: 8; y: 146
            width: 600; height: 28
            visible: screen.activeFilters.length > 0
            clip: true
            Row {
                spacing: 6
                Repeater {
                    model: screen.mode === "list" ? screen.activeFilters.slice(0, 3) : []
                    Rectangle {
                        id: chipItem
                        required property var modelData
                        width: Math.min(chipLabel.implicitWidth + 16, 166)
                        height: 28
                        radius: Theme.radiusSm
                        color: Theme.surfaceSelected
                        border.color: Theme.selected
                        Label {
                            id: chipLabel
                            anchors.fill: parent
                            anchors.leftMargin: 8
                            anchors.rightMargin: 8
                            verticalAlignment: Text.AlignVCenter
                            elide: Text.ElideRight
                            font.pixelSize: Theme.fontSm
                            font.bold: true
                            color: Theme.selected
                            text: chipItem.modelData.label || ""
                        }
                    }
                }
                Rectangle {
                    visible: screen.activeFilters.length > 3
                    width: moreChipLabel.implicitWidth + 16
                    height: 28
                    radius: Theme.radiusSm
                    color: Theme.surfaceMuted
                    border.color: Theme.borderSubtle
                    Label {
                        id: moreChipLabel
                        anchors.centerIn: parent
                        font.pixelSize: Theme.fontSm
                        font.bold: true
                        color: Theme.textSecondary
                        text: "+" + (screen.activeFilters.length - 3) + " more"
                    }
                }
            }
        }
        Rectangle {
            objectName: "refundEmptyState"
            x: 8; y: screen.activeFilters.length > 0 ? 180 : 148
            width: 600; height: 108
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            visible: screen.mode === "list" && (screen.r.sales || []).length === 0
            Label {
                x: 16; y: 20; width: 568
                font.pixelSize: Theme.fontBody; font.bold: true
                text: screen.r.filtered ? "No sales match the current filters." : "No sales yet."
            }
            Label {
                x: 16; y: 52; width: 568
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSm; color: Theme.textMuted
                text: screen.r.filtered
                    ? "Adjust Search / Filters or tap Reset to show all sales."
                    : "Completed sales will appear here for receiptless lookup and refunds."
            }
        }
        Column {
            objectName: "refundSalesList"
            x: 8; y: screen.activeFilters.length > 0 ? 180 : 148; spacing: 6
            Repeater {
                model: screen.mode === "list" ? screen.r.sales : []
                ListRow {
                    id: saleRow
                    required property var modelData
                    readonly property string statusText: saleRow.modelData.refunded && saleRow.modelData.corrected
                        ? "(has a refund) \u00b7 (corrected)"
                        : (saleRow.modelData.refunded ? "(has a refund)" : (saleRow.modelData.corrected ? "(corrected)" : ""))
                    width: 600; height: 74; clip: true
                    accessibleName: "Sale " + saleRow.modelData.number
                        + (saleRow.modelData.total ? ", " + saleRow.modelData.total : "")
                        + (saleRow.modelData.payment ? ", " + saleRow.modelData.payment : "")
                        + (saleRow.modelData.items ? ", " + saleRow.modelData.items : "")
                        + (saleRow.statusText ? ", " + saleRow.statusText : "")
                    onTapped: screen.app.refunds.refundOpen(saleRow.modelData.number)
                    Label {
                        x: 14; y: 6; width: 410
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontMd; font.bold: true
                        text: "Sale " + saleRow.modelData.number
                    }
                    Label {
                        x: 14; y: 28; width: 410
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontSm; color: Theme.textMuted
                        text: saleRow.modelData.when + "  \u00b7  " + saleRow.modelData.clerk
                            + (saleRow.modelData.payment ? "  \u00b7  " + saleRow.modelData.payment : "")
                            + (saleRow.modelData.customer ? "  \u00b7  " + saleRow.modelData.customer : "")
                    }
                    Label {
                        x: 14; y: 49; width: 572
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontSm; color: Theme.textSecondary
                        text: saleRow.modelData.items || ""
                    }
                    Label {
                        anchors.right: parent.right; anchors.rightMargin: 14
                        y: 6
                        font.pixelSize: Theme.fontLg; font.bold: true
                        text: saleRow.modelData.total
                    }
                    Label {
                        visible: saleRow.statusText !== ""
                        anchors.right: parent.right; anchors.rightMargin: 14
                        y: 28
                        font.pixelSize: Theme.fontSm; color: Theme.textMuted
                        text: saleRow.statusText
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
            onTurned: function(delta) { screen.app.refunds.refundTurn(delta) }
        }
        Rectangle {
            id: scanBanner
            objectName: "refundScanBanner"
            x: 632; y: 64
            width: 376; height: 84
            radius: Theme.radiusMd
            color: Theme.successSurface
            border.color: Theme.successBorder

            Rectangle {
                x: 12; y: 18
                width: 48; height: 48
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.successBorder

                Row {
                    anchors.centerIn: parent
                    spacing: 2
                    Rectangle { width: 3; height: 22; color: Theme.successText }
                    Rectangle { width: 1; height: 22; color: Theme.successText }
                    Rectangle { width: 4; height: 22; color: Theme.successText }
                    Rectangle { width: 2; height: 22; color: Theme.successText }
                    Rectangle { width: 1; height: 22; color: Theme.successText }
                    Rectangle { width: 3; height: 22; color: Theme.successText }
                }
            }

            Column {
                x: 72
                anchors.verticalCenter: parent.verticalCenter
                width: 292
                spacing: 2

                Label {
                    width: parent.width
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.successText
                    text: "Scan receipt barcode"
                }
                Label {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontSm
                    color: Theme.successText
                    text: "Scan receipt barcode or type number below (R-104)."
                }
            }
        }

        Rectangle {
            x: 632; y: 160
            width: 376; height: 496
            radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.borderSubtle

            Label {
                x: 16; y: 12
                width: 344
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: Theme.fontSm
                color: Theme.textMuted
                text: "Or type the receipt number"
            }
            Rectangle {
                x: 16; y: 38
                width: 344; height: 56
                radius: Theme.radiusMd
                color: Theme.surfaceMuted
                border.color: Theme.borderSubtle

                Label {
                    anchors.centerIn: parent
                    font.pixelSize: Theme.fontH1
                    font.bold: true
                    text: screen.r.entry || "-"
                }
            }
            Keypad {
                app: screen.app
                x: 16; y: 106
                keyWidth: 109
                keyHeight: 68
                allowDecimal: false
            }
            Btn {
                x: 16; y: 416
                width: 344; height: 64
                primary: true
                text: "Open that sale"
                enabled: (screen.r.entry || "") !== ""
                reason: "Enter receipt number"
                onTapped: screen.app.refunds.refundOpenTyped()
            }
        }
        Label { x: 632; y: 668; width: 376; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.st.message }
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
                    Btn { x: 12; y: 60; width: 220; height: 48; visible: delegateItem.modelData.counted; selected: delegateItem.modelData.restock; text: delegateItem.modelData.restock ? "Back into stock: yes" : "Back into stock: no"; onTapped: screen.app.refunds.refundRestock(delegateItem.modelData.row) }
                    Row {
                        x: 260; y: 60; spacing: 8
                        Btn { width: 64; height: 48; size: 26; text: "\u2212"; enabled: delegateItem.modelData.left; onTapped: screen.app.refunds.refundStep(delegateItem.modelData.row, -1) }
                        Btn { width: 80; height: 48; size: 22; text: delegateItem.modelData.back; enabled: delegateItem.modelData.left; onTapped: screen.app.refunds.refundType(delegateItem.modelData.row) }
                        Btn { width: 64; height: 48; size: 26; text: "+"; enabled: delegateItem.modelData.left; onTapped: screen.app.refunds.refundStep(delegateItem.modelData.row, 1) }
                        Btn { width: 96; height: 48; text: "All"; enabled: delegateItem.modelData.left; onTapped: screen.app.refunds.refundLineAll(delegateItem.modelData.row) }
                    }
                }
            }
        }
        Row {
            id: actions
            x: 8; y: 568; spacing: 8
            property int count: 3 + (screen.r.canReprint && screen.hasPastRefunds ? 1 : 0) + (screen.r.showCorrect ? 1 : 0)
            property int each: (600 - 8 * (count - 1)) / count
            Btn { width: actions.each; height: 64; size: actions.count > 4 ? 16 : 18; text: "Everything"; onTapped: screen.app.refunds.refundAll(true) }
            Btn { width: actions.each; height: 64; size: actions.count > 4 ? 16 : 18; text: "Clear"; onTapped: screen.app.refunds.refundAll(false) }
            Btn {
                width: actions.each; height: 64
                size: 16
                text: "Receipt"
                onTapped: screen.app.refunds.refundViewReceipt()
            }
            Btn {
                visible: !!(screen.r.canReprint && screen.hasPastRefunds)
                width: actions.each; height: 64
                size: 16
                enabled: !screen.r.printing
                text: screen.r.printing ? "Printing" : "Reprint refund"
                onTapped: {
                    if (screen.pastRefunds.length > 1) {
                        screen.slipPage = 0
                        screen.choosingSlip = true
                    } else {
                        screen.app.refunds.refundReprintSlip(screen.pastRefunds[0].id)
                    }
                }
            }
            Btn {
                visible: !!(screen.r.showCorrect)
                width: actions.each; height: 64
                size: 16
                enabled: !!(screen.r.canCorrect)
                reason: screen.r.correctReason || ""
                text: "Correct payment"
                onTapped: screen.app.corrections.correctionOpen()
            }
        }
        Pager {
            x: 8; y: 640
            visible: screen.mode === "sale" && screen.r.pages > 1
            page: screen.r.page || 0
            pages: screen.r.pages || 1
            onTurned: function(delta) { screen.app.refunds.refundTurn(delta) }
        }
        Label {
            x: 8; y: 704; width: 600; wrapMode: Text.WordWrap; font.bold: true
            color: (!screen.r.printerAlert && !screen.st.message && !!screen.r.reprintStatus) ? Theme.successText : Theme.danger
            text: screen.r.printerAlert || screen.st.message || screen.r.reprintStatus || ""
        }
    }

    Item {
        visible: screen.typing
        Label { x: 16; y: 72; width: 580; elide: Text.ElideRight; font.pixelSize: Theme.fontH2; font.bold: true; text: screen.typing ? screen.r.typing.name : "" }
        Label { x: 16; y: 116; text: screen.typing ? screen.r.typing.ask : "" }
        Label { x: 16; y: 150; font.pixelSize: Theme.fontDisplayLg; text: screen.r.entry || "0" }
        Keypad { app: screen.app; x: 16; y: 224; allowDecimal: !!(screen.typing && screen.r.typing.allowDecimal) }
        Btn { x: 16; y: 560; width: 160; height: 72; text: "Cancel"; onTapped: screen.app.refunds.refundTypeCancel() }
        Btn { x: 184; y: 560; width: 160; height: 72; primary: true; text: "Set"; enabled: (screen.r.entry || "") !== ""; reason: "Enter a quantity"; onTapped: screen.app.refunds.refundTyped() }
        Label { x: 16; y: 648; width: 580; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.st.message }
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
            onTurned: function(delta) { screen.app.refunds.refundTurn(delta) }
        }
        Label { x: 16; y: 592; width: 580; text: screen.mode === "review" ? "Reason: " + screen.r.reason : "" }
        Label { x: 16; y: 626; width: 580; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.st.message }
        // Not where Review was, so a double tap cannot save a refund unread.
        Btn { x: 8; y: 688; width: 600; height: 72; primary: true; size: 22; text: "Confirm refund"; onTapped: screen.app.refunds.refundConfirm() }
    }

    // ----- what goes back to the customer -----
    TouchScrollArea {
        id: summaryPane
        x: 624; y: 64
        width: 392
        height: screen.mode === "review" ? 696 : 492
        radius: Theme.radiusMd
        color: Theme.surface
        border.color: Theme.borderSubtle
        border.width: 1
        visible: (screen.mode === "sale" && !screen.typing) || screen.mode === "review"
        flickableObjectName: "refundSummaryFlickable"
        thumbObjectName: "refundSummaryScrollThumb"
        showLocalControls: true
        controlsDivider: true
        controlHeight: 48
        controlHorizontalPadding: 8
        controlTopMargin: 8
        controlBottomPadding: 8
        viewportLeftPadding: 10
        viewportRightPadding: overflowing ? 14 : 10
        viewportTopPadding: 8
        viewportBottomPadding: 8
        thumbWidth: 6
        thumbRightMargin: 3
        thumbTrackPadding: 8
        contentHeight: summaryCol.implicitHeight

        Column {
            id: summaryCol
            width: summaryPane.viewport.width
            spacing: 5

                Label { width: summaryCol.width; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; color: Theme.textMuted; text: screen.r.paid || "" }
                Label { visible: !!screen.r.saleNote; width: summaryCol.width; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: screen.r.saleNote ? "Note: " + screen.r.saleNote : "" }
                Label { font.pixelSize: Theme.fontHeading; text: "Give back" }
                Label { visible: !screen.r.gives || screen.r.gives.length === 0; font.pixelSize: Theme.fontDisplayLg; font.bold: true; text: "$0.00" }
                Repeater {
                    model: screen.brief ? [] : screen.given
                    Column {
                        id: giveRow
                        required property var modelData
                        width: summaryCol.width
                        Label { font.pixelSize: Theme.fontDisplaySm; font.bold: true; text: giveRow.modelData.amount }
                        Label { width: summaryCol.width; wrapMode: Text.WordWrap; text: giveRow.modelData.label }
                    }
                }
                Column {
                    width: summaryCol.width
                    spacing: 4
                    visible: screen.brief
                    Repeater {
                        model: screen.brief ? screen.given.slice(0, screen.fits) : []
                        Item {
                            id: briefRow
                            required property var modelData
                            width: summaryCol.width; height: 24
                            Label { width: 136; height: 24; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12; font.pixelSize: Theme.fontLg; font.bold: true; text: briefRow.modelData.amount }
                            Label { x: 142; width: summaryCol.width - 142; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontMd; elide: Text.ElideRight; text: briefRow.modelData.label }
                        }
                    }
                    Label { visible: screen.given.length > screen.fits; width: summaryCol.width; font.pixelSize: Theme.fontMd; text: "and " + (screen.given.length - screen.fits) + " more, listed on the review" }
                }
                Label { visible: !!screen.r.forfeited; width: summaryCol.width; wrapMode: Text.WordWrap; color: Theme.danger; text: "Customer gives up " + (screen.r.forfeited || "") }
                Label { visible: !!screen.r.problem; width: summaryCol.width; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.r.problem || "" }

                Column {
                    width: summaryCol.width
                    spacing: 8
                    visible: screen.mode === "sale" && !screen.typing
                    Row {
                        spacing: 8
                        visible: choices.count > 0
                        Repeater {
                            id: choices
                            model: screen.mode === "sale" ? screen.r.choices : []
                            Btn { required property var modelData; required property int index; width: (summaryCol.width - 8) / 2; height: 48; size: 16; selected: screen.r.choice === index; text: modelData; onTapped: screen.app.refunds.refundChoose(index) }
                        }
                    }
                    Btn { width: summaryCol.width; height: 48; visible: !!screen.r.cardPaid; selected: !!screen.r.cashInstead; text: screen.r.cashInsteadText || ""; onTapped: screen.app.refunds.refundCashInstead() }
                    Btn {
                        objectName: "refundStoreCreditBtn"
                        width: summaryCol.width; height: 48
                        visible: !!screen.r.storeCreditEligible
                        selected: !!screen.r.storeCredit
                        text: screen.r.storeCredit ? "Refund to store credit: yes" : "Refund to store credit: no"
                        onTapped: screen.app.refunds.refundStoreCredit()
                    }
                    Row {
                        spacing: 8
                        visible: !!screen.r.storeCredit
                        Btn {
                            width: summaryCol.width - 104 - 8; height: 48; size: 15
                            text: "Code: " + (screen.r.storeCreditCode || "Enter code")
                            onTapped: screen.app.refunds.refundStoreCreditEnterCode()
                        }
                        Btn {
                            width: 104; height: 48; size: 15
                            text: "New code"
                            onTapped: screen.app.refunds.refundStoreCreditNewCode()
                        }
                    }
                    Label {
                        visible: !!screen.r.storeCredit && !!screen.r.storeCreditNote
                        width: summaryCol.width; elide: Text.ElideRight
                        font.pixelSize: Theme.fontSm; color: Theme.primary
                        text: screen.r.storeCreditNote || ""
                    }
                    Label { width: summaryCol.width; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "Customer keeps " + (screen.r.keep || "") + " of goods" }
                }
            }
    }
    Grid {
        x: 624; y: 564; columns: 2; spacing: 8
        visible: screen.mode === "sale" && !screen.typing
        Repeater {
            model: screen.mode === "sale" ? screen.r.reasons : []
            Btn { required property var modelData; width: 192; height: 52; size: 16; selected: screen.r.reason === modelData; text: modelData; onTapped: screen.app.refunds.refundReason(modelData) }
        }
    }
    Btn { x: 624; y: 688; width: 392; height: 72; primary: true; size: 22; visible: screen.mode === "sale" && !screen.typing; text: screen.r.reason ? "Review" : "Choose a reason"; enabled: !!screen.r.ready; reason: screen.r.reason ? "Select items first" : ""; onTapped: screen.app.refunds.refundReview() }

    // ----- saved -----
    Item {
        anchors.fill: parent
        visible: screen.mode === "done"

        TouchScrollArea {
            id: doneScroll
            flickableObjectName: "refundDoneFlickable"
            thumbObjectName: "refundDoneScrollThumb"
            anchors.top: parent.top
            anchors.topMargin: 56
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: doneFooter.top
            showLocalControls: true
            controlsDivider: true
            controlHeight: 48
            controlHorizontalPadding: 152
            controlTopMargin: 8
            controlBottomPadding: 8
            thumbWidth: 6
            thumbRightMargin: 6
            thumbTrackPadding: 8
            contentHeight: doneCol.implicitHeight

            Column {
                id: doneCol
                width: doneScroll.viewport.width
                topPadding: 16
                bottomPadding: 16
                spacing: 12
                Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontH1; font.bold: true; text: "Refund saved. Give back:" }
                Label { anchors.horizontalCenter: parent.horizontalCenter; visible: screen.mode === "done" && screen.r.gives.length === 0; font.pixelSize: Theme.fontDisplayXl; font.bold: true; text: "$0.00" }
                Repeater {
                    model: screen.mode === "done" ? screen.given : []
                    Grid {
                        id: delegateItem4
                        required property var modelData
                        anchors.horizontalCenter: parent.horizontalCenter
                        columns: screen.doneBrief ? 2 : 1
                        columnSpacing: 16
                        horizontalItemAlignment: Grid.AlignHCenter
                        verticalItemAlignment: Grid.AlignVCenter
                        Label { font.pixelSize: screen.doneBrief ? Theme.fontH2 : Theme.fontDisplayXl; font.bold: true; text: delegateItem4.modelData.amount }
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
                    objectName: "refundDoneSummaryCard"
                    anchors.horizontalCenter: parent.horizontalCenter
                    width: 720
                    height: refundSummaryLines.height + 20
                    visible: !!(screen.r.doneLines && screen.r.doneLines.length > 0)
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
            }
        }
        Rectangle {
            id: doneFooter
            objectName: "refundDoneFooter"
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: 100
            color: Theme.canvasBg

            Rectangle {
                anchors.top: parent.top
                anchors.left: parent.left
                anchors.right: parent.right
                height: 1
                color: Theme.divider
                visible: doneScroll.overflowing
                    && doneScroll.viewport.contentY + doneScroll.viewport.height < doneScroll.viewport.contentHeight - 1
            }

            Row {
                anchors.horizontalCenter: parent.horizontalCenter
                y: 12
                spacing: 16
                Btn {
                    visible: !!screen.r.canReprint
                    width: 300
                    height: 76
                    size: 20
                    enabled: !screen.r.printing
                    text: screen.r.printing ? "Printing" : "Reprint refund receipt"
                    onTapped: screen.app.refunds.refundReprintSlip(screen.r.refundId || 0)
                }
                Btn {
                    width: screen.r.canReprint ? 300 : 328
                    height: 76
                    primary: true
                    size: 22
                    text: "Done"
                    onTapped: screen.app.refunds.refundBack()
                }
            }
        }
    }

    // Which of this sale's refunds to print again, when there is more than one.
    ModalOverlay {
        id: slipModal
        objectName: "refundSlipPickerModal"
        visible: screen.choosingSlip && screen.mode === "sale"
        property int visibleRows: Math.min(screen.pastRefunds.length, screen.slipsPerPage)
        property int listHeight: visibleRows * 64 + Math.max(0, visibleRows - 1) * 8
        property bool hasPages: screen.slipPages > 1
        dialogWidth: 560
        dialogHeight: 60 + listHeight + (hasPages ? 76 : 16) + 56 + 20

        Label {
            x: 24; y: 20; width: 512
            font.pixelSize: Theme.fontTitle; font.bold: true
            text: "Which refund slip?"
        }

        Column {
            x: 24; y: 60; spacing: 8
            Repeater {
                model: screen.choosingSlip
                    ? screen.pastRefunds.slice(screen.slipPage * screen.slipsPerPage, (screen.slipPage + 1) * screen.slipsPerPage)
                    : []
                ListRow {
                    id: slipRow
                    required property var modelData
                    width: 512; height: 64; clip: true
                    accessibleName: "Refund #" + slipRow.modelData.id
                        + (slipRow.modelData.total ? ", " + slipRow.modelData.total : "")
                    onTapped: {
                        var rid = slipRow.modelData.id
                        var appObj = screen.app
                        screen.choosingSlip = false
                        appObj.refunds.refundReprintSlip(rid)
                    }
                    Label {
                        x: 14; y: 8; width: 340
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontBody; font.bold: true
                        text: "Refund #" + slipRow.modelData.id
                    }
                    Label {
                        x: 14; y: 36; width: 340
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontSm; color: Theme.textMuted
                        text: slipRow.modelData.when || ""
                    }
                    Label {
                        anchors.right: parent.right; anchors.rightMargin: 14
                        anchors.verticalCenter: parent.verticalCenter
                        font.pixelSize: Theme.fontLg; font.bold: true
                        text: slipRow.modelData.total || ""
                    }
                }
            }
        }

        Pager {
            x: 24; y: 60 + slipModal.listHeight + 12
            visible: slipModal.hasPages
            barHeight: 52
            buttonWidth: 156
            labelWidth: 184
            page: screen.slipPage
            pages: screen.slipPages
            onTurned: function(delta) {
                screen.slipPage = Math.max(0, Math.min(screen.slipPage + delta, screen.slipPages - 1))
            }
        }

        Btn {
            x: 24
            y: 60 + slipModal.listHeight + (slipModal.hasPages ? 76 : 16)
            width: 512; height: 56
            text: "Cancel"
            onTapped: screen.choosingSlip = false
        }
    }

    // Unified Search / Filters (AND) receiptless sales lookup modal.
    ModalOverlay {
        id: filterModal
        objectName: "refundFilterModal"
        visible: screen.filtersOpen && screen.mode === "list"
        dialogWidth: 760
        dialogHeight: 668

        // ----- Main unified search & filter form -----
        Item {
            anchors.fill: parent
            visible: screen.filterPicker === ""

            Label {
                x: 24; y: 16; width: 712
                font.pixelSize: Theme.fontTitle; font.bold: true
                text: "Search & filter sales"
            }
            Label {
                x: 24; y: 44; width: 712
                font.pixelSize: Theme.fontSm; color: Theme.textMuted
                text: "Combine text search and filters below (AND). Quick date presets also stay active."
            }

            // Row 0: Free-text search
            Label {
                x: 24; y: 70; width: 712
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary
                text: "Search (customer, clerk, payment, product, or amount)"
            }
            Row {
                x: 24; y: 90; spacing: 8
                Btn {
                    objectName: "refundFilterSearchBtn"
                    width: 604; height: 48; size: Theme.fontMd
                    selected: !!(screen.r.query)
                    text: screen.r.query ? "Search: " + screen.r.query : "Search text: Any"
                    onTapped: screen.app.refunds.refundSearch()
                }
                Btn {
                    objectName: "refundFilterSearchClearBtn"
                    width: 100; height: 48; size: Theme.fontMd
                    enabled: !!(screen.r.query)
                    text: "Clear"
                    onTapped: screen.app.refunds.refundClearFilter("query")
                }
            }

            // Row 1: Custom local date range
            Label {
                x: 24; y: 146; width: 712
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary
                text: "Custom local date range (YYYY-MM-DD)"
            }
            Row {
                x: 24; y: 166; spacing: 8
                Btn {
                    width: 298; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.dateFrom)
                    text: screen.filterState.dateFrom ? "From: " + screen.filterState.dateFrom : "From date: Any"
                    onTapped: screen.app.refunds.refundEditFilter("date_from")
                }
                Btn {
                    width: 298; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.dateTo)
                    text: screen.filterState.dateTo ? "To: " + screen.filterState.dateTo : "To date: Any"
                    onTapped: screen.app.refunds.refundEditFilter("date_to")
                }
                Btn {
                    width: 100; height: 48; size: Theme.fontMd
                    enabled: !!(screen.filterState.dateFrom || screen.filterState.dateTo)
                    text: "Clear"
                    onTapped: screen.app.refunds.refundClearFilter("date")
                }
            }

            // Row 2: Local time-of-day range
            Label {
                x: 24; y: 222; width: 712
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary
                text: "Time of day (local 24-hour HH:MM)"
            }
            Row {
                x: 24; y: 242; spacing: 8
                Btn {
                    width: 298; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.timeFrom)
                    text: screen.filterState.timeFrom ? "From: " + screen.filterState.timeFrom : "From time: Any"
                    onTapped: screen.app.refunds.refundEditFilter("time_from")
                }
                Btn {
                    width: 298; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.timeTo)
                    text: screen.filterState.timeTo ? "To: " + screen.filterState.timeTo : "To time: Any"
                    onTapped: screen.app.refunds.refundEditFilter("time_to")
                }
                Btn {
                    width: 100; height: 48; size: Theme.fontMd
                    enabled: !!(screen.filterState.timeFrom || screen.filterState.timeTo)
                    text: "Clear"
                    onTapped: screen.app.refunds.refundClearFilter("time")
                }
            }

            // Row 3: Product / item & Customer
            Label {
                x: 24; y: 298; width: 348
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary
                text: "Product / item (name or code)"
            }
            Row {
                x: 24; y: 318; spacing: 8
                Btn {
                    width: 244; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.itemQuery)
                    text: screen.filterState.itemQuery ? screen.filterState.itemQuery : "Any product"
                    onTapped: screen.app.refunds.refundEditFilter("item")
                }
                Btn {
                    width: 96; height: 48; size: Theme.fontMd
                    enabled: !!(screen.filterState.itemQuery)
                    text: "Clear"
                    onTapped: screen.app.refunds.refundClearFilter("item")
                }
            }
            Label {
                x: 388; y: 298; width: 348
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary
                text: "Customer (optional)"
            }
            Row {
                x: 388; y: 318; spacing: 8
                Btn {
                    width: 244; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.customer)
                    text: screen.filterState.customer ? screen.filterState.customer : "Any customer"
                    onTapped: screen.app.refunds.refundEditFilter("customer")
                }
                Btn {
                    width: 96; height: 48; size: Theme.fontMd
                    enabled: !!(screen.filterState.customer)
                    text: "Clear"
                    onTapped: screen.app.refunds.refundClearFilter("customer")
                }
            }

            // Row 4: Clerk & Payment method
            Label {
                x: 24; y: 374; width: 348
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary
                text: "Clerk (historical attribution)"
            }
            Row {
                x: 24; y: 394; spacing: 8
                Btn {
                    objectName: "refundFilterClerkBtn"
                    width: 244; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.clerk)
                    text: screen.filterState.clerk ? screen.filterState.clerk : "Any clerk"
                    onTapped: {
                        screen.filterPickerPage = 0
                        screen.filterPicker = "clerk"
                    }
                }
                Btn {
                    width: 96; height: 48; size: Theme.fontMd
                    enabled: !!(screen.filterState.clerk)
                    text: "Clear"
                    onTapped: screen.app.refunds.refundClearFilter("clerk")
                }
            }
            Label {
                x: 388; y: 374; width: 348
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary
                text: "Payment method"
            }
            Row {
                x: 388; y: 394; spacing: 8
                Btn {
                    objectName: "refundFilterMethodBtn"
                    width: 244; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.paymentMethod)
                    text: screen.filterState.paymentMethodLabel ? screen.filterState.paymentMethodLabel : "Any method"
                    onTapped: {
                        screen.filterPickerPage = 0
                        screen.filterPicker = "method"
                    }
                }
                Btn {
                    width: 96; height: 48; size: Theme.fontMd
                    enabled: !!(screen.filterState.paymentMethod)
                    text: "Clear"
                    onTapped: screen.app.refunds.refundClearFilter("method")
                }
            }

            // Row 5: Amount exact or range
            Label {
                x: 24; y: 450; width: 712
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary
                text: "Sale total (exact or min \u2013 max)"
            }
            Row {
                x: 24; y: 470; spacing: 8
                Btn {
                    width: 196; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.amountMin)
                    text: screen.filterState.amountMin ? "Min: " + screen.filterState.amountMin : "Min: Any"
                    onTapped: screen.app.refunds.refundEditFilter("amount_min")
                }
                Btn {
                    width: 196; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.amountMax)
                    text: screen.filterState.amountMax ? "Max: " + screen.filterState.amountMax : "Max: Any"
                    onTapped: screen.app.refunds.refundEditFilter("amount_max")
                }
                Btn {
                    width: 196; height: 48; size: Theme.fontMd
                    selected: !!(screen.filterState.amountExact)
                    text: screen.filterState.amountExact ? "Exact: " + screen.filterState.amountExact : "Exact amount"
                    onTapped: screen.app.refunds.refundEditFilter("amount_exact")
                }
                Btn {
                    width: 100; height: 48; size: Theme.fontMd
                    enabled: !!(screen.filterState.amountMin || screen.filterState.amountMax)
                    text: "Clear"
                    onTapped: screen.app.refunds.refundClearFilter("amount")
                }
            }

            // Validation / live match count
            Label {
                x: 24; y: 528; width: 712; height: 44
                wrapMode: Text.WordWrap
                verticalAlignment: Text.AlignVCenter
                font.pixelSize: Theme.fontMd
                font.bold: !!(screen.st.message)
                color: screen.st.message ? Theme.danger : Theme.textMuted
                text: screen.st.message || ("Matching results: " + (screen.r.countLabel || "0 sales"))
            }

            // Footer
            Row {
                x: 24; y: 584; spacing: 16
                Btn {
                    width: 220; height: 64; size: Theme.fontBody
                    enabled: !!(screen.r.filtered)
                    text: "Reset all"
                    onTapped: screen.app.refunds.refundResetFilters()
                }
                Btn {
                    width: 476; height: 64; size: Theme.fontBody
                    primary: true
                    text: "Done"
                    onTapped: screen.filtersOpen = false
                }
            }
        }

        // ----- Sub-picker for clerk or payment method -----
        Item {
            anchors.fill: parent
            visible: screen.filterPicker !== ""

            Label {
                x: 24; y: 16; width: 712
                font.pixelSize: Theme.fontTitle; font.bold: true
                text: screen.filterPicker === "clerk" ? "Filter by clerk" : "Filter by payment method"
            }
            Label {
                x: 24; y: 44; width: 712
                font.pixelSize: Theme.fontSm; color: Theme.textMuted
                text: screen.filterPicker === "clerk"
                    ? "Includes historical sale attributions, even after a clerk is renamed."
                    : "Matches standing payments on the sale."
            }

            Btn {
                x: 24; y: 76; width: 712; height: 48; size: Theme.fontMd
                selected: screen.filterPicker === "clerk"
                    ? !(screen.filterState.clerk)
                    : !(screen.filterState.paymentMethod)
                text: screen.filterPicker === "clerk" ? "Any clerk" : "Any payment method"
                onTapped: {
                    if (screen.filterPicker === "clerk") {
                        screen.app.refunds.refundSetClerkFilter("")
                    } else {
                        screen.app.refunds.refundSetPaymentMethod("")
                    }
                    screen.filterPicker = ""
                }
            }

            Grid {
                x: 24; y: 136; columns: 2; spacing: 8
                visible: screen.filterPicker === "clerk"
                Repeater {
                    model: screen.filterPicker === "clerk"
                        ? screen.clerkOptions.slice(
                            screen.filterPickerPage * screen.filterPickerPerPage,
                            (screen.filterPickerPage + 1) * screen.filterPickerPerPage
                        )
                        : []
                    Btn {
                        id: clerkChoice
                        required property var modelData
                        width: 352; height: 52; size: Theme.fontMd
                        selected: (screen.filterState.clerk || "").toLowerCase() === String(clerkChoice.modelData).toLowerCase()
                        text: String(clerkChoice.modelData)
                        onTapped: {
                            screen.app.refunds.refundSetClerkFilter(String(clerkChoice.modelData))
                            screen.filterPicker = ""
                        }
                    }
                }
            }

            Grid {
                x: 24; y: 136; columns: 2; spacing: 8
                visible: screen.filterPicker === "method"
                Repeater {
                    model: screen.filterPicker === "method"
                        ? screen.paymentOptions.slice(
                            screen.filterPickerPage * screen.filterPickerPerPage,
                            (screen.filterPickerPage + 1) * screen.filterPickerPerPage
                        )
                        : []
                    Btn {
                        id: methodChoice
                        required property var modelData
                        width: 352; height: 52; size: Theme.fontMd
                        selected: (screen.filterState.paymentMethod || "") === String(methodChoice.modelData.key || "")
                        text: String(methodChoice.modelData.label || "")
                        onTapped: {
                            screen.app.refunds.refundSetPaymentMethod(String(methodChoice.modelData.key || ""))
                            screen.filterPicker = ""
                        }
                    }
                }
            }

            Pager {
                x: 24; y: 500
                visible: screen.filterPickerPages > 1
                barHeight: 52
                buttonWidth: 180
                labelWidth: 336
                page: screen.filterPickerPage
                pages: screen.filterPickerPages
                onTurned: function(delta) {
                    screen.filterPickerPage = Math.max(0, Math.min(screen.filterPickerPage + delta, screen.filterPickerPages - 1))
                }
            }

            Btn {
                x: 24; y: 584; width: 712; height: 64; size: Theme.fontBody
                primary: true
                text: "Back to filters"
                onTapped: screen.filterPicker = ""
            }
        }
    }
}
