import QtQuick

Item {
    required property var app
    id: screen
    property var st: screen.app.status
    property var c: screen.app.closing.view
    // A day with cash put right has a row more, so all of them stand a little closer.
    readonly property int rowHeight: c.cashCorrections ? 21 : 24
    readonly property int rowSize: c.cashCorrections ? 17 : 18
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
    Btn { x: 620; y: 696; width: 328; height: 64; size: Theme.fontMd; visible: (!!c.corrections || (c.correctionEntries || []).length > 0) && !screen.listing; text: c.correctionNote ? "Payments corrected\nincl. closed days" : "Payments corrected"; onTapped: screen.listing = true }
    CorrectionsList { visible: screen.listing; ways: c.correctionWays || []; entries: c.correctionEntries || []; note: c.correctionNote || ""; onDone: screen.listing = false }

    Column {
        visible: !screen.listing
        x: 24
        y: 64
        width: 560
        spacing: 4

        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: c.since || "" }
        Column {
            spacing: 0
            Repeater {
                model: [{ "method": "", "sales": "Sales", "refunds": "Refunds" }].concat(c.pagedMethods || [], [{ "method": "Total", "sales": c.totalSales, "refunds": c.totalRefunds }])
                Item {
                    property bool strong: modelData.method === "" || modelData.method === "Total"
                    width: 560
                    height: screen.rowHeight
                    Label { width: 250; elide: Text.ElideRight; font.pixelSize: screen.rowSize; font.bold: parent.strong; text: modelData.method }
                    Label { x: 260; width: 140; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; font.bold: parent.strong; text: modelData.sales || "" }
                    Label { x: 420; width: 140; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; font.bold: parent.strong; text: modelData.refunds || "" }
                }
            }
        }
        Pager {
            visible: (c.methodPages || 1) > 1
            barHeight: 48
            buttonWidth: 176
            labelWidth: 192
            page: c.methodPage || 0
            pages: c.methodPages || 1
            onTurned: function(delta) { screen.app.closing.closeTurnMethods(delta) }
        }
        Label { visible: !!c.invoicesPaid; width: 560; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Besides that, invoices paid: " + (c.invoicesPaid || "") }
        Label { visible: !!c.storedValue; width: 560; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontBodySm; color: Theme.primary; text: c.storedValue || "" }

        Rectangle { width: 560; height: 1; color: Theme.borderSubtle }

        Label { font.pixelSize: Theme.fontBody; font.bold: true; color: Theme.textMuted; text: "Cash drawer" }
        Column {
            spacing: 0
            Repeater {
                model: [["Opening float", c.float], ["Cash sales", c.sales]].concat(c.invoiceCash ? [["Invoices paid in cash", c.invoiceCash]] : [], c.cashCorrections ? [["Cash corrections", c.cashCorrections]] : [], [["Float top-ups", c.topUps], ["Cash refunds", c.refunds], ["Cash payouts", c.payouts], ["Cash drops", c.drops]])
                Item {
                    width: 560
                    height: screen.rowHeight
                    Label { font.pixelSize: screen.rowSize; text: modelData[0] }
                    Label { x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; text: modelData[1] || "" }
                }
            }
        }
        // The totals stand in the same columns as the figures they are made of.
        Item {
            width: 560
            height: 30
            Label { font.pixelSize: Theme.fontHeading; font.bold: true; text: "Expected in drawer" }
            Label { objectName: "closeExpectedAmount"; x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontHeading; font.bold: true; text: c.expected || "" }
        }
        Item {
            visible: !!c.counted
            width: 560
            height: screen.rowHeight
            Label { font.pixelSize: screen.rowSize; text: c.countedLabel || "" }
            Label { objectName: "closeCountedAmount"; x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; text: c.counted || "" }
        }
        Item {
            visible: !!c.difference
            width: 560
            height: screen.rowHeight
            Label { font.pixelSize: screen.rowSize; font.bold: !!c.hasVariance; color: c.hasVariance ? Theme.danger : Theme.textPrimary; text: "Difference" }
            Label { objectName: "closeDifferenceAmount"; x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: screen.rowSize; font.bold: !!c.hasVariance; color: c.hasVariance ? Theme.danger : Theme.textPrimary; text: c.difference || "" }
        }
        Label {
            id: staleWarning
            visible: !!c.stale
            width: 560
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontBody
            font.bold: true
            color: Theme.danger
            text: "The drawer changed after this count. Count again."
        }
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
        // Finishing a stale count answers with the warning that already stands above.
        Label { width: 560; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontMd; color: Theme.selected; font.bold: true; visible: !(c.stale && screen.st.message.endsWith(staleWarning.text)); text: screen.st.message }
    }

    // Entry column (default when not confirming)
    Item {
        visible: !c.confirming && !screen.listing
        // Mode switch: Lump sum vs Count bills & coins
        Row {
            x: 608
            y: 60
            spacing: 8
            Btn {
                width: 200
                height: 48
                size: Theme.fontBodySm
                selected: c.mode !== "denominations"
                text: "Lump sum"
                onTapped: screen.app.closing.setCloseMode("lump_sum")
            }
            Btn {
                width: 200
                height: 48
                size: Theme.fontBodySm
                selected: c.mode === "denominations"
                text: "Count bills & coins"
                onTapped: screen.app.closing.setCloseMode("denominations")
            }
        }

        // Lump-sum numeric keypad mode
        Item {
            id: lumpSum
            visible: c.mode !== "denominations"
            // After a count is saved, show it rather than "$0" until another is typed.
            // A count the drawer or a later change has overtaken is not shown as the saved one.
            readonly property bool showingSaved: !!c.counted && !c.entry && !c.stale && !c.unsaved
            Label { x: 620; y: 116; font.pixelSize: Theme.fontMd; text: lumpSum.showingSaved ? "Saved count. Type to count again." : "Type the counted cash" }
            Label { objectName: "closeKeypadReadout"; x: 620; y: 140; font.pixelSize: Theme.fontDisplaySm; text: lumpSum.showingSaved ? c.counted : "$" + (c.entry || "0") }
            Keypad { app: screen.app; x: 620; y: 204; keyHeight: 64 }
        }

        // Bill & coin denomination counter mode
        Item {
            visible: c.mode === "denominations"

            // Running total and Clear
            Label {
                x: 608
                y: 112
                width: 272
                height: 32
                font.pixelSize: Theme.fontHeading
                font.bold: true
                text: c.denominationTotal || "$0.00"
            }
            Label {
                x: 608
                y: 144
                width: 272
                height: 20
                font.pixelSize: Theme.fontSm
                font.bold: c.denominationDiff < 0
                color: c.denominationDiff === 0 ? Theme.primary : c.denominationDiff < 0 ? Theme.danger : Theme.textMuted
                text: c.denominationStatus || ""
            }
            Btn {
                objectName: "clearDenominationsBtn"
                x: 888
                y: 114
                width: 128
                height: 48
                size: Theme.fontBodySm
                danger: !!c.confirmClear
                selected: !!c.confirmClear
                enabled: !c.typing && !!c.hasDenominations
                text: c.confirmClear ? "Confirm clear" : "Clear"
                onTapped: screen.app.closing.clearDenominations()
            }

            // Two columns of six: tap a row to type its count, or step it.
            Grid {
                visible: !c.typing
                x: 608
                y: 172
                rows: 6
                flow: Grid.TopToBottom
                spacing: 8
                Repeater {
                    model: c.denominations || []
                    Item {
                        width: 200
                        height: 48
                        Btn {
                            width: 96
                            height: 48
                            size: Theme.fontBodySm
                            text: modelData.label + " \u00d7 " + modelData.count
                            note: modelData.subtotal
                            onTapped: screen.app.closing.typeDenomination(modelData.cents)
                        }
                        Btn {
                            x: 100
                            width: 48
                            height: 48
                            size: Theme.fontHeading
                            text: "-"
                            enabled: modelData.count > 0
                            onTapped: screen.app.closing.stepDenomination(modelData.cents, -1)
                        }
                        Btn {
                            x: 152
                            width: 48
                            height: 48
                            size: Theme.fontHeading
                            text: "+"
                            onTapped: screen.app.closing.stepDenomination(modelData.cents, 1)
                        }
                    }
                }
            }

            Item {
                visible: !!c.typing
                Label {
                    x: 608
                    y: 168
                    width: 300
                    height: 48
                    verticalAlignment: Text.AlignVCenter
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontHeading
                    font.bold: true
                    text: "How many " + (c.typingLabel || "") + "?   " + (c.typingCount || 0)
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

        Btn { x: 608; y: 508; width: 200; height: 64; primary: !c.canFinish; text: "Save count"; enabled: !!c.canSave; reason: "Type counted cash"; onTapped: screen.app.closing.saveCount() }
        Btn { x: 816; y: 508; width: 200; height: 64; primary: !!c.canFinish; text: "Finish day"; enabled: !!c.canFinish; reason: c.stale ? "Count drawer again" : (c.finishReason || "").indexOf("unfinished") !== -1 ? "Finish checkout first" : c.unsaved ? "Save count again" : "Save a count first"; onTapped: screen.app.closing.finishDay() }
        Column {
            x: 620
            y: 580
            width: 392
            spacing: 8
            Label {
                width: 392
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontBody
                font.bold: true
                color: Theme.danger
                visible: !c.canFinish && !!c.finishReason && c.finishReason !== staleWarning.text
                text: c.finishReason || ""
            }
            Label {
                visible: c.parkedCount > 0
                width: 392
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontMd
                font.bold: true
                color: Theme.danger
                text: (c.parkedCount === 1 ? "1 parked basket is still open." : c.parkedCount + " parked baskets are still open.") + " Resume or discard first, or finish the day and leave " + (c.parkedCount === 1 ? "it" : "them") + " held."
            }
        }
    }

    // Inline confirmation panel when closing with a cash variance or open parked baskets.
    // Positioned at y: 424 (above Finish day at y: 508) so a double tap on Finish day confirms nothing.
    Item {
        visible: !!c.confirming && !screen.listing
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
                    text: "Counted " + (c.counted || "") + " (expected " + (c.expected || "") + ")."
                }
                Label {
                    visible: !!c.hasVariance
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontBody
                    font.bold: true
                    color: Theme.danger
                    text: "Cash drawer difference: " + (c.difference || "") + "."
                }
                Label {
                    visible: c.parkedCount > 0
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontBody
                    font.bold: true
                    color: Theme.danger
                    text: c.parkedCount === 1
                        ? "1 parked basket is still open and will remain held."
                        : c.parkedCount + " parked baskets are still open and will remain held."
                }
                Label {
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontMd
                    color: Theme.textMuted
                    text: "Closing the day is final and cannot be undone. Next day opens with " + (c.counted || "") + "."
                }
            }
        }
        Btn { x: 608; y: 424; width: 200; height: 64; text: "Keep editing"; onTapped: screen.app.closing.cancelClose() }
        Btn { x: 816; y: 424; width: 200; height: 64; primary: true; text: "Confirm close"; onTapped: screen.app.closing.confirmClose() }
    }
}
