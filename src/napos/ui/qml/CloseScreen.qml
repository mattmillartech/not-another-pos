import QtQuick

Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var c: v.close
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
            onTurned: function(delta) { screen.app.closeTurnMethods(delta) }
        }
        Label { visible: !!c.invoicesPaid; width: 560; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Besides that, invoices paid: " + (c.invoicesPaid || "") }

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
        Label { font.pixelSize: Theme.fontHeading; font.bold: true; text: "Expected in drawer   " + (c.expected || "") }
        Label { visible: !!c.counted; font.pixelSize: Theme.fontBody; text: c.countedLabel + "   " + c.counted }
        Label { visible: !!c.difference; font.pixelSize: Theme.fontBody; color: c.hasVariance ? Theme.danger : Theme.textPrimary; font.bold: !!c.hasVariance; text: "Difference   " + c.difference }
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
            Btn { width: 181; height: 56; text: "No-Sale"; onTapped: screen.app.openDrawer("no_sale") }
            Btn { width: 181; height: 56; text: "Cash Drop"; onTapped: screen.app.openDrawer("cash_drop") }
            Btn { width: 182; height: 56; text: "Float Top-Up"; onTapped: screen.app.openDrawer("float_top_up") }
        }
        // Finishing a stale count answers with the warning that already stands above.
        Label { width: 560; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontMd; color: Theme.selected; font.bold: true; visible: !(c.stale && v.message.endsWith(staleWarning.text)); text: v.message }
    }

    // Entry column (default when not confirming)
    Item {
        visible: !c.confirming && !screen.listing
        // Mode switch: Lump sum vs Count bills & coins
        Row {
            x: 620
            y: 64
            spacing: 8
            Btn {
                width: 176
                height: 42
                size: Theme.fontBodySm
                selected: c.mode !== "denominations"
                text: "Lump sum"
                onTapped: screen.app.setCloseMode("lump_sum")
            }
            Btn {
                width: 196
                height: 42
                size: Theme.fontBodySm
                selected: c.mode === "denominations"
                text: "Count bills & coins"
                onTapped: screen.app.setCloseMode("denominations")
            }
        }

        // Lump-sum numeric keypad mode
        Item {
            visible: c.mode !== "denominations"
            Label { x: 620; y: 112; font.pixelSize: Theme.fontMd; text: "Type the counted cash" }
            Label { x: 620; y: 134; font.pixelSize: Theme.fontDisplaySm; text: "$" + (v.entry || "0") }
            Keypad { app: screen.app; x: 620; y: 182; keyHeight: 52 }
        }

        // Bill & coin denomination counter mode
        Item {
            visible: c.mode === "denominations"

            // Running total and Clear card
            Rectangle {
                x: 620
                y: 112
                width: 380
                height: 58
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle

                Label {
                    x: 12
                    y: 4
                    width: 272
                    height: 28
                    font.pixelSize: Theme.fontHeading
                    font.bold: true
                    text: c.denominationTotal || "$0.00"
                }
                Label {
                    x: 12
                    y: 34
                    width: 272
                    height: 18
                    font.pixelSize: Theme.fontSm
                    font.bold: c.denominationDiff < 0
                    color: c.denominationDiff === 0 ? Theme.primary : c.denominationDiff < 0 ? Theme.danger : Theme.textMuted
                    text: c.denominationStatus || ""
                }
                Btn {
                    x: 292
                    y: 8
                    width: 76
                    height: 42
                    size: Theme.fontBodySm
                    text: "Clear"
                    onTapped: screen.app.clearDenominations()
                }
            }

            // Two-column 12-denomination touch stepper grid
            Rectangle {
                x: 620
                y: 176
                width: 380
                height: 236
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle

                Row {
                    x: 8
                    y: 6
                    spacing: 8

                    // Left column: $100, $50, $20, $10, $5, $2
                    Column {
                        width: 178
                        spacing: 4
                        Repeater {
                            model: [0, 1, 2, 3, 4, 5]
                            Item {
                                readonly property var row: (c.denominations && c.denominations.length > modelData) ? c.denominations[modelData] : ({ "cents": 0, "label": "", "count": 0, "subtotal": "$0.00" })
                                width: 178
                                height: 34

                                Label {
                                    x: 0
                                    y: 0
                                    width: 62
                                    height: 17
                                    verticalAlignment: Text.AlignVCenter
                                    font.pixelSize: Theme.fontSm
                                    font.bold: true
                                    text: parent.row.label
                                }
                                Label {
                                    x: 0
                                    y: 18
                                    width: 62
                                    height: 15
                                    verticalAlignment: Text.AlignVCenter
                                    elide: Text.ElideRight
                                    font.pixelSize: Theme.fontXs
                                    color: Theme.textMuted
                                    text: parent.row.subtotal
                                }
                                Btn {
                                    x: 64
                                    y: 1
                                    width: 36
                                    height: 32
                                    size: Theme.fontBody
                                    text: "-"
                                    enabled: parent.row.count > 0
                                    onTapped: screen.app.stepDenomination(parent.row.cents, -1)
                                }
                                Label {
                                    x: 102
                                    y: 1
                                    width: 34
                                    height: 32
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                    font.pixelSize: Theme.fontMd
                                    font.bold: true
                                    text: String(parent.row.count)
                                }
                                Btn {
                                    x: 138
                                    y: 1
                                    width: 36
                                    height: 32
                                    size: Theme.fontBody
                                    text: "+"
                                    onTapped: screen.app.stepDenomination(parent.row.cents, 1)
                                }
                            }
                        }
                    }

                    // Right column: $1, 50c, 25c, 10c, 5c, 1c
                    Column {
                        width: 178
                        spacing: 4
                        Repeater {
                            model: [6, 7, 8, 9, 10, 11]
                            Item {
                                readonly property var row: (c.denominations && c.denominations.length > modelData) ? c.denominations[modelData] : ({ "cents": 0, "label": "", "count": 0, "subtotal": "$0.00" })
                                width: 178
                                height: 34

                                Label {
                                    x: 0
                                    y: 0
                                    width: 62
                                    height: 17
                                    verticalAlignment: Text.AlignVCenter
                                    font.pixelSize: Theme.fontSm
                                    font.bold: true
                                    text: parent.row.label
                                }
                                Label {
                                    x: 0
                                    y: 18
                                    width: 62
                                    height: 15
                                    verticalAlignment: Text.AlignVCenter
                                    elide: Text.ElideRight
                                    font.pixelSize: Theme.fontXs
                                    color: Theme.textMuted
                                    text: parent.row.subtotal
                                }
                                Btn {
                                    x: 64
                                    y: 1
                                    width: 36
                                    height: 32
                                    size: Theme.fontBody
                                    text: "-"
                                    enabled: parent.row.count > 0
                                    onTapped: screen.app.stepDenomination(parent.row.cents, -1)
                                }
                                Label {
                                    x: 102
                                    y: 1
                                    width: 34
                                    height: 32
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                    font.pixelSize: Theme.fontMd
                                    font.bold: true
                                    text: String(parent.row.count)
                                }
                                Btn {
                                    x: 138
                                    y: 1
                                    width: 36
                                    height: 32
                                    size: Theme.fontBody
                                    text: "+"
                                    onTapped: screen.app.stepDenomination(parent.row.cents, 1)
                                }
                            }
                        }
                    }
                }
            }
        }

        Btn { x: 620; y: 420; width: 380; height: 64; primary: !c.canFinish; text: "Save count"; enabled: !!c.canSave; reason: "Type counted cash"; onTapped: screen.app.saveCount() }
        Btn { x: 620; y: 496; width: 380; height: 64; primary: !!c.canFinish; text: "Finish day"; enabled: !!c.canFinish; reason: c.stale ? "Count drawer again" : (c.finishReason || "").indexOf("unfinished") !== -1 ? "Finish checkout first" : "Save a count first"; onTapped: screen.app.finishDay() }
        Column {
            x: 620
            y: 572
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
    // Keep editing occupies the exact slot of Finish day (x: 620, y: 496) so a double tap cancels.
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
        Btn { x: 620; y: 420; width: 380; height: 64; primary: true; text: "Confirm close"; onTapped: screen.app.confirmClose() }
        Btn { x: 620; y: 496; width: 380; height: 64; text: "Keep editing"; onTapped: screen.app.cancelClose() }
    }
}
