pragma ComponentBehavior: Bound
import QtQuick

// Historical day closes, newest first, with CSV export and Z-report view/reprint.
Item {
    required property Controller app
    id: screen
    property var r: screen.app.reports.view
    property var st: screen.app.status

    // Filter bar
    DateFilterBar {
        x: 8
        y: 128
        presets: [["all", "All", 72], ["today", "Today", 88], ["7d", "7 days", 92], ["30d", "30 days", 96]]
        datePreset: screen.r.datePreset || "all"
        actionText: "Variance only"
        actionSelected: !!(screen.r.varianceOnly)
        actionWidth: 148
        filtered: !!(screen.r.filtered)
        resetWidth: 88
        onPresetSelected: function(key) { screen.app.reports.reportClosesDatePreset(key) }
        onActionTapped: screen.app.reports.reportClosesVarianceOnly()
        onResetTapped: screen.app.reports.reportClosesResetFilters()
    }

    // Column headers
    Item {
        x: 8
        y: 184
        width: 1008
        height: 26
        Label { x: 8; width: 224; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Date" }
        Label { x: 240; width: 150; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Admin" }
        Label { x: 398; width: 136; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Expected" }
        Label { x: 542; width: 136; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Counted" }
        Label { x: 686; width: 170; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Over / short" }
        Label { x: 876; width: 124; horizontalAlignment: Text.AlignHCenter; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Z-report" }
    }
    Rectangle { x: 8; y: 212; width: 1008; height: 1; color: Theme.border }

    Label {
        x: 16
        y: 232
        visible: (screen.r.rows || []).length === 0
        font.pixelSize: Theme.fontBody
        color: Theme.textMuted
        text: screen.r.filtered ? "No matching day closes." : "No day closes recorded yet."
    }

    Column {
        x: 8
        y: 214
        Repeater {
            model: screen.r.rows || []
            ListRow {
                id: delegateItem
                required property var modelData
                required property int index
                width: 1008
                height: 54
                radius: 0
                bordered: false
                baseColor: index % 2 ? Theme.surfaceRowAlt : "transparent"
                accessibleName: (delegateItem.modelData.when || "")
                    + (delegateItem.modelData.admin ? ", " + delegateItem.modelData.admin : "")
                    + (delegateItem.modelData.counted ? ", counted " + delegateItem.modelData.counted : "")
                onTapped: screen.app.reports.reportOpenClose(delegateItem.modelData.id)
                Label { x: 8; width: 224; height: 54; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.when }
                Label { x: 240; width: 150; height: 54; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.admin }
                Label { x: 398; width: 136; height: 54; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.expected }
                Label { x: 542; width: 136; height: 54; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.counted }
                Label {
                    x: 686; width: 170; height: 54
                    horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Theme.fontBody; font.bold: !!delegateItem.modelData.hasVariance
                    color: delegateItem.modelData.hasVariance ? Theme.danger : Theme.textPrimary
                    text: delegateItem.modelData.difference
                }
                Btn {
                    x: 876; y: 3; width: 124; height: 48
                    size: 16
                    text: "Z-report"
                    onTapped: screen.app.reports.reportOpenClose(delegateItem.modelData.id)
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
        Label { x: 8; width: 380; height: 40; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; font.bold: true; text: "Total (" + (screen.r.totalLabel || "0 closes") + ")" }
        Label {
            x: 686; width: 170; height: 40
            horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontBody; font.bold: true
            color: screen.r.hasTotalVariance ? Theme.danger : Theme.textPrimary
            text: screen.r.totalDifference || (screen.app.currency && screen.app.currency.zero) || ""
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
        text: screen.st.message || screen.r.unfinished || "Tap any close row to view or reprint its Z-report."
    }

    Pager {
        x: 8; y: 696; barHeight: 64; buttonWidth: 144; labelWidth: 168
        page: screen.r.page || 0
        pages: screen.r.pages || 1
        onTurned: function(delta) { screen.app.reports.reportTurn(delta) }
    }
    Btn { x: 696; y: 696; width: 320; height: 64; primary: true; size: 20; text: "Export CSV"; onTapped: screen.app.reports.reportExport() }
}
