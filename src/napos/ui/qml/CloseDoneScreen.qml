pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: screen
    property var d: screen.app.closing.doneView
    readonly property string backTarget: topBar.backText
    // A fresh close has neither Back nor Exit: Done is the way out, and it signs the clerk out.
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: screen.d.fromHistory ? "Day close Z-report" : "Close day"
        backText: screen.listing ? "Summary" : screen.d.fromHistory ? "Day closes" : ""
        exitShown: !!screen.d.fromHistory
        onBack: screen.listing ? screen.listing = false : screen.app.closing.closeDone()
    }
    property bool listing: false
    CorrectionsList { visible: screen.listing; ways: screen.d.correctionWays || []; entries: screen.d.correctionEntries || []; note: screen.d.correctionNote || ""; onDone: screen.listing = false }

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
            font.pixelSize: Theme.fontBodySm
            font.bold: !!(screen.d.printerAlert || screen.d.printStatus)
            color: screen.d.printerAlert ? Theme.danger : screen.d.printStatus ? Theme.primary : Theme.textMuted
            visible: !!(screen.d.printerAlert || screen.d.printStatus || screen.d.simulated)
            text: screen.d.printerAlert || screen.d.printStatus || screen.d.simulated || ""
        }
        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: Theme.fontH1
            font.bold: true
            text: screen.d.fromHistory ? "Day close summary" : "Day closed"
        }
        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: Theme.fontBody
            color: Theme.textMuted
            text: (screen.d.when || "") + "  \u00b7  Closed by " + (screen.d.closedBy || "")
        }
        Item { width: 1; height: 6 }
        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: Theme.fontHeading
            font.bold: true
            text: "Counted " + (screen.d.counted || "")
        }
        Label {
            width: 896
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: Theme.fontBody
            font.bold: true
            color: screen.d.hasVariance ? Theme.danger : Theme.primary
            text: (screen.d.differenceText || "") + "  \u00b7  Next opening float " + (screen.d.nextFloat || "")
        }
    }

    // Two-column Z-report summary card
    Rectangle {
        visible: !screen.listing
        x: 64
        y: 238
        width: 896
        height: 432
        radius: Theme.radiusMd
        color: Theme.surface
        border.color: Theme.borderSubtle

        // Center divider
        Rectangle { x: 448; y: 0; width: 1; height: parent.height; color: Theme.borderSubtle }

        // Left column: Sales & refunds
        Item {
            x: 24
            y: 16
            width: 400
            height: 400

            Label { font.pixelSize: Theme.fontBody; font.bold: true; text: "Sales & refunds" }

            // Column headers
            Item {
                y: 34
                width: 400
                height: 24
                Label { x: 200; width: 96; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Sales" }
                Label { x: 304; width: 96; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Refunds" }
            }
            Rectangle { y: 60; width: 400; height: 1; color: Theme.borderSubtle }

            // Payment method rows
            Column {
                y: 62
                width: 400
                spacing: 0
                Repeater {
                    model: screen.d.pagedMethods || []
                    Item {
                        id: delegateItem
                        required property var modelData
                        width: 400
                        height: 36
                        Label { width: 196; height: 36; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.method }
                        Label { x: 200; width: 96; height: 36; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.sales }
                        Label { x: 304; width: 96; height: 36; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.refunds }
                        Rectangle { y: 35; width: 400; height: 1; color: Theme.surfaceRowAlt }
                    }
                }
                Label {
                    visible: (screen.d.pagedMethods || []).length === 0
                    width: 400
                    height: 36
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Theme.fontMd
                    color: Theme.textMuted
                    text: "No sales or refunds."
                }
                Rectangle { width: 400; height: 1; color: Theme.borderSubtle }
                Item {
                    width: 400
                    height: 40
                    Label { width: 196; height: 40; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; font.bold: true; text: "Total" }
                    Label { x: 200; width: 96; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; font.bold: true; text: screen.d.totalSales || "" }
                    Label { x: 304; width: 96; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; font.bold: true; text: screen.d.totalRefunds || "" }
                }
            }

            Pager {
                y: 294
                visible: (screen.d.methodPages || 1) > 1
                barHeight: 48
                buttonWidth: 120
                labelWidth: 144
                page: screen.d.methodPage || 0
                pages: screen.d.methodPages || 1
                onTurned: function(delta) { screen.app.closing.closeDoneTurnMethods(delta) }
            }

            Column {
                y: 344
                width: 400
                spacing: 2
                Label {
                    visible: !!screen.d.storedValue
                    width: 400
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.primary
                    text: screen.d.storedValue || ""
                }
                Label {
                    visible: !!screen.d.invoicesPaid
                    width: 400
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: "Invoices paid: " + (screen.d.invoicesPaid || "")
                }
                Label {
                    visible: !screen.d.fromHistory
                    width: 400
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    text: screen.d.parkedCount > 0
                        ? (screen.d.parkedCount === 1 ? "1 parked basket remains held." : screen.d.parkedCount + " parked baskets remain held.")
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

            Label { font.pixelSize: Theme.fontBody; font.bold: true; text: "Cash drawer" }

            // Closer together when there are rows that most days lack, so that all stay in the card.
            readonly property int extraRows: (screen.d.invoiceCash ? 1 : 0) + (screen.d.cashCorrections ? 1 : 0)
            readonly property bool hasBreakdown: !!(screen.d.denominationSummary)
            property int rowHeight: hasBreakdown ? (extraRows > 0 ? 30 : 35) : (extraRows > 0 ? 36 : 44)
            readonly property int expectedHeight: hasBreakdown ? 38 : 46

            id: drawer
            Column {
                id: drawerRows
                y: 38
                width: 400
                spacing: 0
                Repeater {
                    model: [["Opening float", screen.d.float], ["Cash sales", screen.d.sales]].concat(
                        screen.d.invoiceCash ? [["Invoices paid in cash", screen.d.invoiceCash]] : [],
                        screen.d.cashCorrections ? [["Cash corrections", screen.d.cashCorrections]] : [],
                        [["Float top-ups", screen.d.topUps], ["Cash refunds", screen.d.refunds], ["Cash payouts", screen.d.payouts], ["Cash drops", screen.d.drops]]
                    )
                    Item {
                        id: delegateItem2
                        required property var modelData
                        width: 400
                        height: drawer.rowHeight
                        Label { width: 250; height: drawer.rowHeight; verticalAlignment: Text.AlignVCenter; font.pixelSize: drawer.hasBreakdown && drawer.extraRows > 0 ? Theme.fontMd : Theme.fontBody; text: delegateItem2.modelData[0] }
                        Label { x: 250; width: 150; height: drawer.rowHeight; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: drawer.hasBreakdown && drawer.extraRows > 0 ? Theme.fontMd : Theme.fontBody; text: delegateItem2.modelData[1] || "" }
                        Rectangle { y: drawer.rowHeight - 1; width: 400; height: 1; color: Theme.surfaceRowAlt }
                    }
                }
                Rectangle { width: 400; height: 1; color: Theme.borderSubtle }
                Item {
                    width: 400
                    height: drawer.expectedHeight
                    Label { width: 250; height: drawer.expectedHeight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; font.bold: true; text: "Expected in drawer" }
                    Label { x: 250; width: 150; height: drawer.expectedHeight; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; font.bold: true; text: screen.d.expected || "" }
                }
                Rectangle { visible: drawer.hasBreakdown; width: 400; height: 1; color: Theme.surfaceRowAlt }
            }
            Item {
                visible: drawer.hasBreakdown
                anchors.top: drawerRows.bottom
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.bottom: parent.bottom
                anchors.topMargin: 6

                Label {
                    id: breakdownHeading
                    width: parent.width
                    font.pixelSize: Theme.fontSm
                    font.bold: true
                    color: Theme.textMuted
                    text: "Cash breakdown"
                }
                Flickable {
                    id: breakdownScroll
                    objectName: "closeDoneDenominationScroll"
                    anchors.top: breakdownHeading.bottom
                    anchors.topMargin: 2
                    anchors.left: parent.left
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    contentWidth: width
                    contentHeight: breakdownText.implicitHeight
                    clip: true
                    boundsBehavior: Flickable.StopAtBounds

                    Label {
                        id: breakdownText
                        objectName: "closeDoneDenominationSummary"
                        width: breakdownScroll.width - 8
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSm
                        color: Theme.textPrimary
                        text: screen.d.denominationSummary || ""
                    }
                }
                Rectangle {
                    visible: breakdownScroll.contentHeight > breakdownScroll.height && breakdownScroll.height > 0
                    anchors.right: parent.right
                    y: breakdownScroll.y + breakdownScroll.visibleArea.yPosition * breakdownScroll.height
                    width: 4
                    height: Math.max(16, breakdownScroll.visibleArea.heightRatio * breakdownScroll.height)
                    radius: 2
                    color: Theme.borderSubtle
                }
            }
        }
    }

    ScrollButtons {
        x: 12
        y: 688
        height: 64
        width: parent.width - 24
        subject: "Cash"
        viewport: breakdownScroll
    }
    // Bottom primary actions
    Row {
        visible: !screen.listing
        anchors.horizontalCenter: parent.horizontalCenter
        y: 688
        spacing: 16
        Btn {
            visible: !!screen.d.canPrint
            width: 240
            height: 64
            text: screen.d.printing ? "Printing" : screen.d.reprint ? "Reprint Z-report" : "Print Z-report"
            enabled: !screen.d.printing
            onTapped: screen.app.closing.printZReport()
        }
        Btn {
            width: 240
            height: 64
            size: Theme.fontMd
            visible: !!screen.d.corrections || (screen.d.correctionEntries || []).length > 0
            text: screen.d.correctionNote ? "Payments corrected\nincl. closed days" : "Payments corrected"
            onTapped: screen.listing = true
        }
        Btn {
            width: 240
            height: 64
            primary: true
            visible: !screen.d.fromHistory
            text: "Done"
            onTapped: screen.app.closing.closeDone()
        }
    }
}
