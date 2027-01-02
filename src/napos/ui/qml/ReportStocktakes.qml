pragma ComponentBehavior: Bound
import QtQuick

// Completed stocktake sessions, newest first, with variance detail drill-down and CSV export.
Item {
    required property Controller app
    id: screen
    property var r: screen.app.reports.view
    property var st: screen.app.status

    // Column headers
    Item {
        x: 8
        y: 132
        width: 1008
        height: 28
        Label { x: 8; width: 176; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Date" }
        Label { x: 192; width: 72; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Session" }
        Label { x: 272; width: 196; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Scope" }
        Label { x: 476; width: 144; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Reason" }
        Label { x: 628; width: 88; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Changed" }
        Label { x: 724; width: 144; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Cost impact" }
        Label { x: 876; width: 124; horizontalAlignment: Text.AlignHCenter; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Variance" }
    }
    Rectangle { x: 8; y: 162; width: 1008; height: 1; color: Theme.border }

    Label {
        x: 16
        y: 184
        visible: (screen.r.rows || []).length === 0
        font.pixelSize: Theme.fontBody
        color: Theme.textMuted
        text: "No completed stocktakes recorded yet."
    }

    Column {
        x: 8
        y: 164
        Repeater {
            model: screen.r.rows || []
            ListRow {
                id: delegateItem
                required property var modelData
                required property int index
                width: 1008
                height: 58
                radius: 0
                bordered: false
                baseColor: delegateItem.index % 2 ? Theme.surfaceRowAlt : "transparent"
                onTapped: screen.app.reports.reportOpenStocktake(delegateItem.modelData.id)
                Label { x: 8; width: 176; height: 58; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; text: delegateItem.modelData.when }
                Label { x: 192; width: 72; height: 58; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; font.bold: true; text: delegateItem.modelData.session }
                Label { x: 272; width: 196; height: 58; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; text: delegateItem.modelData.scope }
                Label { x: 476; width: 144; height: 58; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; text: delegateItem.modelData.reason }
                Label { x: 628; width: 88; height: 58; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.changed }
                Label {
                    x: 724; width: 144; height: 58
                    horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Theme.fontBody
                    font.bold: !!(delegateItem.modelData.costNegative || delegateItem.modelData.costPositive)
                    color: delegateItem.modelData.costNegative ? Theme.danger : delegateItem.modelData.costPositive ? Theme.primary : Theme.textPrimary
                    text: delegateItem.modelData.costImpact
                }
                Btn {
                    x: 876; y: 5; width: 124; height: 48
                    size: 16
                    text: "Details"
                    onTapped: screen.app.reports.reportOpenStocktake(delegateItem.modelData.id)
                }
            }
        }
    }

    Rectangle { x: 8; y: 594; width: 1008; height: 1; color: Theme.border }

    // Summary & status row
    Item {
        x: 8
        y: 602
        width: 1008
        height: 40
        Label { x: 8; width: 420; height: 40; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; font.bold: true; text: "Total (" + (screen.r.totalLabel || "0 stocktakes") + ")" }
        Label {
            x: 724; width: 144; height: 40
            horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontBody; font.bold: true
            color: screen.r.totalCostNegative ? Theme.danger : screen.r.totalCostPositive ? Theme.primary : Theme.textPrimary
            text: screen.r.totalCostImpact || "$0.00"
        }
    }
    Label {
        x: 16
        y: 648
        width: 992
        height: 36
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: Theme.fontMd
        font.bold: !!screen.st.message
        color: screen.st.message ? (screen.st.messageGood ? Theme.primary : Theme.danger) : Theme.textMuted
        text: screen.st.message || "Tap any stocktake to review item variance and export its CSV."
    }

    Pager {
        x: 8; y: 696; barHeight: 64; buttonWidth: 144; labelWidth: 168
        page: screen.r.page || 0
        pages: screen.r.pages || 1
        onTurned: function(delta) { screen.app.reports.reportTurn(delta) }
    }
    Btn { x: 696; y: 696; width: 320; height: 64; primary: true; size: 20; text: "Export CSV"; onTapped: screen.app.reports.reportExport() }
}
