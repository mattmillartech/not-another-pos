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
    Header { app: screen.app; title: "ADMIN  \u00b7  Close day"; admin: true; adminNav: true; bannerRight: c.corrections && !screen.listing ? 480 : 688 }
    Btn { x: 488; y: 4; width: 200; height: 48; size: 15; visible: !!c.corrections && !screen.listing; text: c.correctionNote ? "Payments corrected\nincl. closed days" : "Payments corrected"; onTapped: screen.listing = true }
    CorrectionsList { visible: screen.listing; ways: c.correctionWays || []; note: c.correctionNote || ""; onDone: screen.listing = false }

    Column {
        visible: !screen.listing
        x: 24
        y: 64
        width: 560
        spacing: 4

        Label { font.pixelSize: 16; color: "#4a545e"; text: c.since || "" }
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
        Label { visible: !!c.invoicesPaid; width: 560; wrapMode: Text.WordWrap; font.pixelSize: 15; color: "#4a545e"; text: "Besides that, invoices paid: " + (c.invoicesPaid || "") }

        Rectangle { width: 560; height: 1; color: "#c3cad1" }

        Label { font.pixelSize: 18; font.bold: true; color: "#4a545e"; text: "Cash drawer" }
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
        Label { font.pixelSize: 24; font.bold: true; text: "Expected in drawer   " + (c.expected || "") }
        Label { visible: !!c.counted; font.pixelSize: 18; text: c.countedLabel + "   " + c.counted }
        Label { visible: !!c.difference; font.pixelSize: 18; color: c.hasVariance ? "#a3261b" : "#16202a"; font.bold: !!c.hasVariance; text: "Difference   " + c.difference }
        Label {
            id: staleWarning
            visible: !!c.stale
            width: 560
            wrapMode: Text.WordWrap
            font.pixelSize: 18
            font.bold: true
            color: "#a3261b"
            text: "The drawer changed after this count. Count again."
        }
    }

    Column {
        visible: !screen.listing
        x: 24
        y: 632
        spacing: 6
        Label { font.pixelSize: 16; color: "#4a545e"; text: "Cash drawer actions" }
        Row {
            spacing: 8
            Btn { width: 181; height: 56; text: "No-Sale"; onTapped: screen.app.openDrawer("no_sale") }
            Btn { width: 181; height: 56; text: "Cash Drop"; onTapped: screen.app.openDrawer("cash_drop") }
            Btn { width: 182; height: 56; text: "Float Top-Up"; onTapped: screen.app.openDrawer("float_top_up") }
        }
        // Finishing a stale count answers with the warning that already stands above.
        Label { width: 560; wrapMode: Text.WordWrap; font.pixelSize: 16; color: "#1f3b57"; font.bold: true; visible: !(c.stale && v.message.endsWith(staleWarning.text)); text: v.message }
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
                height: 44
                size: 15
                selected: c.mode !== "denominations"
                text: "Lump sum"
                onTapped: screen.app.setCloseMode("lump_sum")
            }
            Btn {
                width: 196
                height: 44
                size: 15
                selected: c.mode === "denominations"
                text: "Count bills & coins"
                onTapped: screen.app.setCloseMode("denominations")
            }
        }

        // Lump-sum numeric keypad mode
        Item {
            visible: c.mode !== "denominations"
            Label { x: 620; y: 116; font.pixelSize: 16; text: "Type the counted cash" }
            Label { x: 620; y: 138; font.pixelSize: 36; text: "$" + (v.entry || "0") }
            Keypad { app: screen.app; x: 620; y: 188; keyHeight: 58 }
        }

        // Bill & coin denomination counter mode
        Item {
            visible: c.mode === "denominations"

            // Running total and Clear card
            Rectangle {
                x: 620
                y: 116
                width: 380
                height: 66
                radius: 8
                color: "white"
                border.color: "#c3cad1"

                Label {
                    x: 12
                    y: 6
                    width: 272
                    height: 32
                    font.pixelSize: 28
                    font.bold: true
                    text: c.denominationTotal || "$0.00"
                }
                Label {
                    x: 12
                    y: 40
                    width: 272
                    height: 20
                    font.pixelSize: 14
                    font.bold: c.denominationDiff < 0
                    color: c.denominationDiff === 0 ? "#14633f" : c.denominationDiff < 0 ? "#a3261b" : "#4a545e"
                    text: c.denominationStatus || ""
                }
                Btn {
                    x: 292
                    y: 11
                    width: 76
                    height: 44
                    size: 15
                    text: "Clear"
                    onTapped: screen.app.clearDenominations()
                }
            }

            // Two-column 12-denomination touch stepper grid
            Rectangle {
                x: 620
                y: 190
                width: 380
                height: 254
                radius: 8
                color: "white"
                border.color: "#c3cad1"

                Row {
                    x: 8
                    y: 8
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
                                height: 36

                                Label {
                                    x: 0
                                    y: 0
                                    width: 62
                                    height: 18
                                    verticalAlignment: Text.AlignVCenter
                                    font.pixelSize: 15
                                    font.bold: true
                                    text: parent.row.label
                                }
                                Label {
                                    x: 0
                                    y: 19
                                    width: 62
                                    height: 16
                                    verticalAlignment: Text.AlignVCenter
                                    elide: Text.ElideRight
                                    font.pixelSize: 12
                                    color: "#4a545e"
                                    text: parent.row.subtotal
                                }
                                Btn {
                                    x: 64
                                    y: 1
                                    width: 36
                                    height: 34
                                    size: 18
                                    text: "-"
                                    enabled: parent.row.count > 0
                                    onTapped: screen.app.stepDenomination(parent.row.cents, -1)
                                }
                                Label {
                                    x: 102
                                    y: 1
                                    width: 34
                                    height: 34
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                    font.pixelSize: 16
                                    font.bold: true
                                    text: String(parent.row.count)
                                }
                                Btn {
                                    x: 138
                                    y: 1
                                    width: 36
                                    height: 34
                                    size: 18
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
                                height: 36

                                Label {
                                    x: 0
                                    y: 0
                                    width: 62
                                    height: 18
                                    verticalAlignment: Text.AlignVCenter
                                    font.pixelSize: 15
                                    font.bold: true
                                    text: parent.row.label
                                }
                                Label {
                                    x: 0
                                    y: 19
                                    width: 62
                                    height: 16
                                    verticalAlignment: Text.AlignVCenter
                                    elide: Text.ElideRight
                                    font.pixelSize: 12
                                    color: "#4a545e"
                                    text: parent.row.subtotal
                                }
                                Btn {
                                    x: 64
                                    y: 1
                                    width: 36
                                    height: 34
                                    size: 18
                                    text: "-"
                                    enabled: parent.row.count > 0
                                    onTapped: screen.app.stepDenomination(parent.row.cents, -1)
                                }
                                Label {
                                    x: 102
                                    y: 1
                                    width: 34
                                    height: 34
                                    horizontalAlignment: Text.AlignHCenter
                                    verticalAlignment: Text.AlignVCenter
                                    font.pixelSize: 16
                                    font.bold: true
                                    text: String(parent.row.count)
                                }
                                Btn {
                                    x: 138
                                    y: 1
                                    width: 36
                                    height: 34
                                    size: 18
                                    text: "+"
                                    onTapped: screen.app.stepDenomination(parent.row.cents, 1)
                                }
                            }
                        }
                    }
                }
            }
        }

        Btn { x: 620; y: 452; width: 380; height: 64; primary: !c.canFinish; text: "Save count"; enabled: !!c.canSave; reason: "Type counted cash"; onTapped: screen.app.saveCount() }
        Btn { x: 620; y: 528; width: 380; height: 64; primary: !!c.canFinish; text: "Finish day"; enabled: !!c.canFinish; reason: c.stale ? "Count drawer again" : (c.finishReason || "").indexOf("unfinished") !== -1 ? "Finish checkout first" : "Save a count first"; onTapped: screen.app.finishDay() }
        Column {
            x: 620
            y: 604
            width: 392
            spacing: 8
            Label {
                width: 392
                wrapMode: Text.WordWrap
                font.pixelSize: 18
                font.bold: true
                color: "#a3261b"
                visible: !c.canFinish && !!c.finishReason && c.finishReason !== staleWarning.text
                text: c.finishReason || ""
            }
            Label {
                visible: c.parkedCount > 0
                width: 392
                wrapMode: Text.WordWrap
                font.pixelSize: 16
                font.bold: true
                color: "#a3261b"
                text: (c.parkedCount === 1 ? "1 parked basket is still open." : c.parkedCount + " parked baskets are still open.") + " Resume or discard first, or finish the day and leave " + (c.parkedCount === 1 ? "it" : "them") + " held."
            }
        }
    }

    // Inline confirmation panel when closing with a cash variance or open parked baskets.
    // Keep editing occupies the exact slot of Finish day (x: 620, y: 528) so a double tap cancels.
    Item {
        visible: !!c.confirming && !screen.listing
        Rectangle {
            x: 620
            y: 68
            width: 380
            height: 360
            radius: 8
            color: "white"
            border.color: "#c3cad1"
            Column {
                x: 20
                y: 20
                width: 340
                spacing: 14
                Label { width: 340; font.pixelSize: 24; font.bold: true; text: "Check before closing" }
                Label {
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: 18
                    text: "Counted " + (c.counted || "") + " (expected " + (c.expected || "") + ")."
                }
                Label {
                    visible: !!c.hasVariance
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: 18
                    font.bold: true
                    color: "#a3261b"
                    text: "Cash drawer difference: " + (c.difference || "") + "."
                }
                Label {
                    visible: c.parkedCount > 0
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: 18
                    font.bold: true
                    color: "#a3261b"
                    text: c.parkedCount === 1
                        ? "1 parked basket is still open and will remain held."
                        : c.parkedCount + " parked baskets are still open and will remain held."
                }
                Label {
                    width: 340
                    wrapMode: Text.WordWrap
                    font.pixelSize: 16
                    color: "#4a545e"
                    text: "Closing the day is final and cannot be undone. Next day opens with " + (c.counted || "") + "."
                }
            }
        }
        Btn { x: 620; y: 452; width: 380; height: 64; primary: true; text: "Confirm close"; onTapped: screen.app.confirmClose() }
        Btn { x: 620; y: 528; width: 380; height: 64; text: "Keep editing"; onTapped: screen.app.cancelClose() }
    }
}
