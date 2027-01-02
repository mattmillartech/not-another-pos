pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: screen
    property var st: screen.app.status
    property var c: screen.app.closing.view
    // Compact the summary rows when extra reconciliation details make the left column vertically tight.
    readonly property bool compactRows: !!screen.c.cashCorrections
        || !!screen.c.storedValue
        || (!!screen.c.invoicesPaid && invoicesPaidLabel.lineCount > 1)
        || ((screen.c.methodPages || 1) > 1 && (!!screen.c.invoicesPaid || !!screen.c.invoiceCash))
    readonly property int rowHeight: screen.compactRows ? 21 : 24
    readonly property int rowSize: screen.compactRows ? 17 : 18
    readonly property bool summaryOverflows: closeSummaryColumn.implicitHeight > 560
    readonly property bool staleWarningVisibleInViewport: staleWarning.visible
        && staleWarning.height > 0
        && staleWarning.y >= closeSummaryFlickable.contentY
        && (staleWarning.y + staleWarning.height) <= (closeSummaryFlickable.contentY + closeSummaryFlickable.height + 1)
    property bool listing: false
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Close day"
        backText: screen.listing ? "Close day" : "Reports"
        onBack: screen.listing ? screen.listing = false : screen.app.go("reports")
    }
    Row {
        x: 608
        y: 696
        spacing: 8
        visible: !screen.listing
        Btn {
            objectName: "printXReportBtn"
            width: 200
            height: 64
            size: Theme.fontMd
            visible: !!screen.c.canPrint
            text: screen.c.printingXReport ? "Printing" : "Print X-report"
            enabled: !screen.c.printingXReport
            onTapped: screen.app.closing.printXReport()
        }
        Btn {
            width: 200
            height: 64
            size: Theme.fontMd
            visible: !!screen.c.corrections || (screen.c.correctionEntries || []).length > 0
            text: screen.c.correctionNote ? "Payments corrected\nincl. closed days" : "Payments corrected"
            onTapped: screen.listing = true
        }
    }
    CorrectionsList { visible: screen.listing; ways: screen.c.correctionWays || []; entries: screen.c.correctionEntries || []; note: screen.c.correctionNote || ""; onDone: screen.listing = false }

    Flickable {
        id: closeSummaryFlickable
        objectName: "closeSummaryFlickable"
        visible: !screen.listing
        x: 24
        y: 64
        width: 560
        height: screen.summaryOverflows ? 504 : 560
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        contentWidth: width
        contentHeight: closeSummaryColumn.implicitHeight
        interactive: contentHeight > height
        onContentHeightChanged: {
            var maxOffset = Math.max(0, contentHeight - height)
            if (contentY > maxOffset) contentY = maxOffset
        }
        onHeightChanged: {
            var maxOffset = Math.max(0, contentHeight - height)
            if (contentY > maxOffset) contentY = maxOffset
        }

        Column {
            id: closeSummaryColumn
            width: closeSummaryFlickable.width
            spacing: 4

            Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: screen.c.since || "" }
            Column {
                spacing: 0
                Repeater {
                    model: [{ "method": "", "sales": "Sales", "refunds": "Refunds" }].concat(screen.c.pagedMethods || [], [{ "method": "Total", "sales": screen.c.totalSales, "refunds": screen.c.totalRefunds }])
                    Item {
                        id: delegateItem
                        required property var modelData
                        property bool strong: modelData.method === "" || modelData.method === "Total"
                        width: 560
                        height: screen.rowHeight
                        Label { width: 250; elide: Text.ElideRight; font.pixelSize: screen.rowSize; font.bold: parent.strong; text: delegateItem.modelData.method }
                        Label { x: 260; width: 140; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; font.bold: parent.strong; text: delegateItem.modelData.sales || "" }
                        Label { x: 420; width: 140; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; font.bold: parent.strong; text: delegateItem.modelData.refunds || "" }
                    }
                }
            }
            Pager {
                visible: (screen.c.methodPages || 1) > 1
                barHeight: 48
                buttonWidth: 176
                labelWidth: 192
                page: screen.c.methodPage || 0
                pages: screen.c.methodPages || 1
                onTurned: function(delta) { screen.app.closing.closeTurnMethods(delta) }
            }
            Label {
                id: invoicesPaidLabel
                visible: !!screen.c.invoicesPaid
                width: 560
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontBodySm
                color: Theme.textMuted
                text: "Besides that, invoices paid: " + (screen.c.invoicesPaid || "")
            }
            Label { visible: !!screen.c.storedValue; width: 560; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontBodySm; color: Theme.primary; text: screen.c.storedValue || "" }

            Rectangle { width: 560; height: 1; color: Theme.borderSubtle }

            Label { font.pixelSize: Theme.fontBody; font.bold: true; color: Theme.textMuted; text: "Cash drawer" }
            Column {
                spacing: 0
                Repeater {
                    model: [["Opening float", screen.c.float], ["Cash sales", screen.c.sales]].concat(screen.c.invoiceCash ? [["Invoices paid in cash", screen.c.invoiceCash]] : [], screen.c.cashCorrections ? [["Cash corrections", screen.c.cashCorrections]] : [], [["Float top-ups", screen.c.topUps], ["Cash refunds", screen.c.refunds], ["Cash payouts", screen.c.payouts], ["Cash drops", screen.c.drops]])
                    Item {
                        id: delegateItem2
                        required property var modelData
                        width: 560
                        height: screen.rowHeight
                        Label { font.pixelSize: screen.rowSize; text: delegateItem2.modelData[0] }
                        Label { x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; text: delegateItem2.modelData[1] || "" }
                    }
                }
            }
            // The totals stand in the same columns as the figures they are made of.
            Item {
                width: 560
                height: 30
                Label { font.pixelSize: Theme.fontHeading; font.bold: true; text: "Expected in drawer" }
                Label { objectName: "closeExpectedAmount"; x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontHeading; font.bold: true; text: screen.c.expected || "" }
            }
            Item {
                visible: !!screen.c.counted
                width: 560
                height: screen.rowHeight
                Label { font.pixelSize: screen.rowSize; text: screen.c.countedLabel || "" }
                Label { objectName: "closeCountedAmount"; x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; text: screen.c.counted || "" }
            }
            Item {
                visible: !!screen.c.difference
                width: 560
                height: screen.rowHeight
                Label { font.pixelSize: screen.rowSize; font.bold: !!screen.c.hasVariance; color: screen.c.hasVariance ? Theme.danger : Theme.textPrimary; text: "Difference" }
                Label { objectName: "closeDifferenceAmount"; x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; font.bold: !!screen.c.hasVariance; color: screen.c.hasVariance ? Theme.danger : Theme.textPrimary; text: screen.c.difference || "" }
            }
            Label {
                id: staleWarning
                objectName: "closeStaleWarning"
                visible: !!screen.c.stale
                width: 560
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontBody
                font.bold: true
                color: Theme.danger
                text: "The drawer changed after this count. Count again."
            }
        }
    }

    Rectangle {
        objectName: "closeSummaryScrollDivider"
        visible: !screen.listing
            && closeSummaryFlickable.contentHeight > closeSummaryFlickable.height
            && closeSummaryFlickable.contentY + closeSummaryFlickable.height < closeSummaryFlickable.contentHeight - 1
        x: closeSummaryFlickable.x
        y: closeSummaryFlickable.y + closeSummaryFlickable.height
        width: closeSummaryFlickable.width
        height: 1
        color: Theme.divider
    }

    ScrollButtons {
        id: closeSummaryScrollButtons
        objectName: "closeSummaryScrollButtons"
        x: 24
        y: 576
        width: 560
        height: 48
        buttonWidth: 176
        subject: "Summary"
        viewport: closeSummaryFlickable
    }

    Column {
        visible: !screen.listing
        x: 24
        y: 632
        spacing: 6
        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Cash drawer actions" }
        Row {
            spacing: 8
            Btn { width: 181; height: 56; text: "No-Sale"; onTapped: screen.app.closing.openDrawer("no_sale") }
            Btn { width: 181; height: 56; text: "Cash Drop"; onTapped: screen.app.closing.openDrawer("cash_drop") }
            Btn { width: 182; height: 56; text: "Float Top-Up"; onTapped: screen.app.closing.openDrawer("float_top_up") }
        }
        // Finishing a stale count answers with the warning when it is already visible above.
        Label { objectName: "closeStatusMessageLabel"; width: 560; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontMd; color: screen.st.messageGood ? Theme.primary : Theme.selected; font.bold: true; visible: !(screen.c.stale && screen.staleWarningVisibleInViewport && screen.st.message.endsWith(staleWarning.text)); text: screen.st.message }
    }

    // Entry column (default when not confirming)
    Item {
        id: entryColumn
        visible: !screen.c.confirming && !screen.listing
        readonly property bool compactDenoms: screen.c.mode === "denominations" && (screen.c.denominations || []).length > 12
        // Mode switch: Lump sum vs Count bills & coins
        Row {
            x: 608
            y: 60
            spacing: 8
            Btn {
                width: 200
                height: 48
                size: Theme.fontBodySm
                selected: screen.c.mode !== "denominations"
                text: "Lump sum"
                onTapped: screen.app.closing.setCloseMode("lump_sum")
            }
            Btn {
                width: 200
                height: 48
                size: Theme.fontBodySm
                selected: screen.c.mode === "denominations"
                text: "Count bills & coins"
                onTapped: screen.app.closing.setCloseMode("denominations")
            }
        }

        // Lump-sum numeric keypad mode
        Item {
            id: lumpSum
            visible: screen.c.mode !== "denominations"
            // After a count is saved, show it rather than "$0" until another is typed.
            // A count the drawer or a later change has overtaken is not shown as the saved one.
            readonly property bool showingSaved: !!screen.c.counted && !screen.c.entry && !screen.c.stale && !screen.c.unsaved
            Label { x: 620; y: 116; font.pixelSize: Theme.fontMd; text: lumpSum.showingSaved ? "Saved count. Type to count again." : "Type the counted cash" }
            Label { objectName: "closeKeypadReadout"; x: 620; y: 140; font.pixelSize: Theme.fontDisplaySm; text: lumpSum.showingSaved ? screen.c.counted : ((screen.app.currency && screen.app.currency.entry) || "") }
            Keypad { app: screen.app; x: 620; y: 204; keyHeight: 64; allowDecimal: !!(screen.app.currency && screen.app.currency.allowDecimal) }
        }

        // Bill & coin denomination counter mode
        Item {
            visible: screen.c.mode === "denominations"

            // Running total and Clear
            Label {
                x: 608
                y: 112
                width: 272
                height: 32
                font.pixelSize: Theme.fontHeading
                font.bold: true
                text: screen.c.denominationTotal || (screen.app.currency && screen.app.currency.zero) || ""
            }
            Label {
                x: 608
                y: 144
                width: 272
                height: 20
                font.pixelSize: Theme.fontSm
                font.bold: screen.c.denominationDiff < 0
                color: screen.c.denominationDiff === 0 ? Theme.primary : screen.c.denominationDiff < 0 ? Theme.danger : Theme.textMuted
                text: screen.c.denominationStatus || ""
            }
            Btn {
                objectName: "clearDenominationsBtn"
                x: 888
                y: 114
                width: 128
                height: 48
                size: Theme.fontBodySm
                danger: !!screen.c.confirmClear
                selected: !!screen.c.confirmClear
                enabled: !screen.c.typing && !!screen.c.hasDenominations
                text: screen.c.confirmClear ? "Confirm clear" : "Clear"
                onTapped: screen.app.closing.clearDenominations()
            }

            // Two columns of six (or seven when a currency has 13 denominations, e.g. EUR): tap a row to type its count, or step it.
            Grid {
                visible: !screen.c.typing
                x: 608
                y: entryColumn.compactDenoms ? 168 : 172
                rows: entryColumn.compactDenoms ? 7 : 6
                flow: Grid.TopToBottom
                rowSpacing: entryColumn.compactDenoms ? 4 : 8
                columnSpacing: 8
                Repeater {
                    model: screen.c.denominations || []
                    Item {
                        id: delegateItem3
                        required property var modelData
                        width: 200
                        height: 48
                        Btn {
                            width: 96
                            height: 48
                            size: Theme.fontBodySm
                            text: delegateItem3.modelData.label + " \u00d7 " + delegateItem3.modelData.count
                            note: delegateItem3.modelData.subtotal
                            onTapped: screen.app.closing.typeDenomination(delegateItem3.modelData.cents)
                        }
                        Btn {
                            x: 100
                            width: 48
                            height: 48
                            size: Theme.fontHeading
                            text: "-"
                            enabled: delegateItem3.modelData.count > 0
                            onTapped: screen.app.closing.stepDenomination(delegateItem3.modelData.cents, -1)
                        }
                        Btn {
                            x: 152
                            width: 48
                            height: 48
                            size: Theme.fontHeading
                            text: "+"
                            onTapped: screen.app.closing.stepDenomination(delegateItem3.modelData.cents, 1)
                        }
                    }
                }
            }

            Item {
                visible: !!screen.c.typing
                Label {
                    x: 608
                    y: 168
                    width: 300
                    height: 48
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontHeading
                    font.bold: true
                    text: "How many " + (screen.c.typingLabel || "") + "?   " + (screen.c.typingCount || 0)
                }
                Btn {
                    objectName: "cancelDenominationBtn"
                    x: 916
                    y: 168
                    width: 100
                    height: 48
                    size: Theme.fontBodySm
                    text: "Cancel"
                    onTapped: screen.app.closing.cancelDenomination()
                }
                Keypad {
                    app: screen.app
                    x: 608
                    y: 222
                    keyWidth: 130
                    keyHeight: 64
                    allowDecimal: false
                    bottomLeftKey: "OK"
                    keyHandler: function(k) { screen.app.closing.denominationKey(k) }
                }
            }
        }

        Btn { x: 608; y: entryColumn.compactDenoms ? 536 : 508; width: 200; height: 64; primary: !screen.c.canFinish; text: "Save count"; enabled: !!screen.c.canSave; reason: "Type counted cash"; onTapped: screen.app.closing.saveCount() }
        Btn { x: 816; y: entryColumn.compactDenoms ? 536 : 508; width: 200; height: 64; primary: !!screen.c.canFinish; text: "Finish day"; enabled: !!screen.c.canFinish; reason: screen.c.stale ? "Count drawer again" : (screen.c.finishReason || "").indexOf("unfinished") !== -1 ? "Finish checkout first" : screen.c.unsaved ? "Save count again" : "Save a count first"; onTapped: screen.app.closing.finishDay() }
        Column {
            x: 620
            y: entryColumn.compactDenoms ? 608 : 580
            width: 392
            spacing: 8
            Label {
                objectName: "closeFinishReasonLabel"
                width: 392
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontBody
                font.bold: true
                color: Theme.danger
                visible: !screen.c.canFinish && !!screen.c.finishReason && !(screen.staleWarningVisibleInViewport && screen.c.finishReason === staleWarning.text)
                text: screen.c.finishReason || ""
            }
            Label {
                visible: screen.c.parkedCount > 0
                width: 392
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontMd
                font.bold: true
                color: Theme.danger
                text: (screen.c.parkedCount === 1 ? "1 parked basket is still open." : screen.c.parkedCount + " parked baskets are still open.") + " Resume or discard first, or finish the day and leave " + (screen.c.parkedCount === 1 ? "it" : "them") + " held."
            }
        }
    }

    // Inline confirmation panel when closing with a cash variance or open parked baskets.
    // Positioned at y: 424 (above Finish day at y: 508) so a double tap on Finish day confirms nothing.
    Item {
        visible: !!screen.c.confirming && !screen.listing
        Rectangle {
            x: 620
            y: 68
            width: 380
            height: 340
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            Column {
                x: 20
                y: 20
                width: 340
                spacing: 14
                Label { width: 340; font.pixelSize: Theme.fontHeading; font.bold: true; text: "Check before closing" }
                Label {
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontBody
                    text: "Counted " + (screen.c.counted || "") + " (expected " + (screen.c.expected || "") + ")."
                }
                Label {
                    visible: !!screen.c.hasVariance
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontBody
                    font.bold: true
                    color: Theme.danger
                    text: "Cash drawer difference: " + (screen.c.difference || "") + "."
                }
                Label {
                    visible: screen.c.parkedCount > 0
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontBody
                    font.bold: true
                    color: Theme.danger
                    text: screen.c.parkedCount === 1
                        ? "1 parked basket is still open and will remain held."
                        : screen.c.parkedCount + " parked baskets are still open and will remain held."
                }
                Label {
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontMd
                    color: Theme.textMuted
                    text: "Closing the day is final and cannot be undone. Next day opens with " + (screen.c.counted || "") + "."
                }
            }
        }
        Btn { x: 608; y: 424; width: 200; height: 64; text: "Keep editing"; onTapped: screen.app.closing.cancelClose() }
        Btn { x: 816; y: 424; width: 200; height: 64; primary: true; text: "Confirm close"; onTapped: screen.app.closing.confirmClose() }
    }
}
