import QtQuick

Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var d: v.closeDone || ({})
    Header { app: screen.app; title: d.fromHistory ? (d.corrections ? "ADMIN  \u00b7  Z-report" : "ADMIN  \u00b7  Day close Z-report") : "ADMIN  \u00b7  Close day"; admin: true; bannerRight: d.corrections && !screen.listing ? 480 : 688 }
    property bool listing: false
    Btn { x: 488; y: 4; width: 200; height: 48; size: 15; visible: !!d.corrections && !screen.listing; text: d.correctionNote ? "Payments corrected\nincl. closed days" : "Payments corrected"; onTapped: screen.listing = true }
    CorrectionsList { visible: screen.listing; ways: d.correctionWays || []; note: d.correctionNote || ""; onDone: screen.listing = false }
    Btn { x: 696; y: 4; width: 144; height: 48; text: "Admin"; onTapped: screen.app.go("admin") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }

    // Centered headline block
    Column {
        visible: !screen.listing
        anchors.horizontalCenter: parent.horizontalCenter
        y: 64
        width: 896
        spacing: 4

        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: 15
            font.bold: !!(d.printerAlert || d.printStatus)
            color: d.printerAlert ? "#a3261b" : d.printStatus ? "#14633f" : "#4a545e"
            visible: !!(d.printerAlert || d.printStatus || d.simulated)
            text: d.printerAlert || d.printStatus || d.simulated || ""
        }
        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: 32
            font.bold: true
            text: d.fromHistory ? "Day close summary" : "Day closed"
        }
        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: 18
            color: "#4a545e"
            text: (d.when || "") + "  \u00b7  Closed by " + (d.closedBy || "")
        }
        Item { width: 1; height: 6 }
        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: 24
            font.bold: true
            text: "Counted " + (d.counted || "")
        }
        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: 18
            font.bold: true
            color: d.hasVariance ? "#a3261b" : "#14633f"
            text: (d.differenceText || "") + "  \u00b7  Next opening float " + (d.nextFloat || "")
        }
    }

    // Two-column Z-report summary card
    Rectangle {
        visible: !screen.listing
        x: 64
        y: 238
        width: 896
        height: 432
        radius: 8
        color: "white"
        border.color: "#c3cad1"

        // Center divider
        Rectangle { x: 448; y: 0; width: 1; height: parent.height; color: "#c3cad1" }

        // Left column: Sales & refunds
        Item {
            x: 24
            y: 16
            width: 400
            height: 400

            Label { font.pixelSize: 18; font.bold: true; text: "Sales & refunds" }

            // Column headers
            Item {
                y: 34
                width: 400
                height: 24
                Label { x: 200; width: 96; horizontalAlignment: Text.AlignRight; font.pixelSize: 15; color: "#4a545e"; text: "Sales" }
                Label { x: 304; width: 96; horizontalAlignment: Text.AlignRight; font.pixelSize: 15; color: "#4a545e"; text: "Refunds" }
            }
            Rectangle { y: 60; width: 400; height: 1; color: "#c3cad1" }

            // Payment method rows
            Column {
                y: 62
                width: 400
                spacing: 0
                Repeater {
                    model: d.pagedMethods || []
                    Item {
                        width: 400
                        height: 36
                        Label { width: 196; height: 36; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: 18; text: modelData.method }
                        Label { x: 200; width: 96; height: 36; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; text: modelData.sales }
                        Label { x: 304; width: 96; height: 36; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; text: modelData.refunds }
                        Rectangle { y: 35; width: 400; height: 1; color: "#e6eaee" }
                    }
                }
                Label {
                    visible: (d.pagedMethods || []).length === 0
                    width: 400
                    height: 36
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: 16
                    color: "#4a545e"
                    text: "No sales or refunds."
                }
                Rectangle { width: 400; height: 1; color: "#c3cad1" }
                Item {
                    width: 400
                    height: 40
                    Label { width: 196; height: 40; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; font.bold: true; text: "Total" }
                    Label { x: 200; width: 96; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; font.bold: true; text: d.totalSales || "" }
                    Label { x: 304; width: 96; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; font.bold: true; text: d.totalRefunds || "" }
                }
            }

            Pager {
                y: 294
                visible: (d.methodPages || 1) > 1
                barHeight: 48
                buttonWidth: 120
                labelWidth: 144
                page: d.methodPage || 0
                pages: d.methodPages || 1
                onTurned: function(delta) { screen.app.closeDoneTurnMethods(delta) }
            }

            Column {
                y: 348
                width: 400
                spacing: 4
                Label {
                    visible: !!d.invoicesPaid
                    width: 400
                    elide: Text.ElideRight
                    font.pixelSize: 15
                    color: "#4a545e"
                    text: "Invoices paid: " + (d.invoicesPaid || "")
                }
                Label {
                    visible: !d.fromHistory
                    width: 400
                    font.pixelSize: 15
                    color: "#4a545e"
                    text: d.parkedCount > 0
                        ? (d.parkedCount === 1 ? "1 parked basket remains held." : d.parkedCount + " parked baskets remain held.")
                        : "No parked baskets held."
                }
            }
        }

        // Right column: Cash drawer reconciliation
        Item {
            x: 472
            y: 16
            width: 400
            height: 400

            Label { font.pixelSize: 18; font.bold: true; text: "Cash drawer" }

            // Closer together when there are rows that most days lack, so that all stay in the card.
            readonly property int extraRows: (d.invoiceCash ? 1 : 0) + (d.cashCorrections ? 1 : 0)
            readonly property bool hasBreakdown: !!(d.denominationSummary)
            property int rowHeight: hasBreakdown ? (extraRows > 0 ? 30 : 35) : (extraRows > 0 ? 36 : 44)
            readonly property int expectedHeight: hasBreakdown ? 38 : 46

            id: drawer
            Column {
                y: 38
                width: 400
                spacing: 0
                Repeater {
                    model: [["Opening float", d.float], ["Cash sales", d.sales]].concat(
                        d.invoiceCash ? [["Invoices paid in cash", d.invoiceCash]] : [],
                        d.cashCorrections ? [["Cash corrections", d.cashCorrections]] : [],
                        [["Float top-ups", d.topUps], ["Cash refunds", d.refunds], ["Cash payouts", d.payouts], ["Cash drops", d.drops]]
                    )
                    Item {
                        width: 400
                        height: drawer.rowHeight
                        Label { width: 250; height: drawer.rowHeight; verticalAlignment: Text.AlignVCenter; font.pixelSize: drawer.hasBreakdown && drawer.extraRows > 0 ? 16 : 18; text: modelData[0] }
                        Label { x: 250; width: 150; height: drawer.rowHeight; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: drawer.hasBreakdown && drawer.extraRows > 0 ? 16 : 18; text: modelData[1] || "" }
                        Rectangle { y: drawer.rowHeight - 1; width: 400; height: 1; color: "#e6eaee" }
                    }
                }
                Rectangle { width: 400; height: 1; color: "#c3cad1" }
                Item {
                    width: 400
                    height: drawer.expectedHeight
                    Label { width: 250; height: drawer.expectedHeight; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; font.bold: true; text: "Expected in drawer" }
                    Label { x: 250; width: 150; height: drawer.expectedHeight; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; font.bold: true; text: d.expected || "" }
                }
                Rectangle { visible: drawer.hasBreakdown; width: 400; height: 1; color: "#e6eaee" }
                Column {
                    visible: drawer.hasBreakdown
                    width: 400
                    topPadding: 6
                    spacing: 2
                    Label {
                        width: 400
                        font.pixelSize: 14
                        font.bold: true
                        color: "#4a545e"
                        text: "Cash breakdown"
                    }
                    Label {
                        width: 400
                        wrapMode: Text.WordWrap
                        maximumLineCount: 3
                        elide: Text.ElideRight
                        font.pixelSize: 14
                        color: "#16202a"
                        text: d.denominationSummary || ""
                    }
                }
            }
        }
    }

    // Bottom primary actions
    Row {
        visible: !screen.listing
        anchors.horizontalCenter: parent.horizontalCenter
        y: 688
        spacing: 16
        Btn {
            visible: !!d.canPrint
            width: 240
            height: 64
            text: d.printing ? "Printing" : d.reprint ? "Reprint Z-report" : "Print Z-report"
            enabled: !d.printing
            onTapped: screen.app.printZReport()
        }
        Btn {
            width: 240
            height: 64
            primary: true
            text: d.fromHistory ? "Back to reports" : "Done"
            onTapped: screen.app.closeDone()
        }
    }
}
