import QtQuick

// Historical day closes, newest first, with CSV export and Z-report view/reprint.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var r: v.reports || ({})

    // Filter bar
    Row {
        x: 8
        y: 128
        spacing: 8
        Repeater {
            model: [["all", "All", 72], ["today", "Today", 88], ["7d", "7 days", 92], ["30d", "30 days", 96]]
            Btn {
                width: modelData[2]; height: 48; size: 16
                selected: (screen.r.datePreset || "all") === modelData[0]
                text: modelData[1]
                onTapped: screen.app.reportClosesDatePreset(modelData[0])
            }
        }
        Btn {
            width: 148; height: 48; size: 16
            selected: !!(screen.r.varianceOnly)
            text: "Variance only"
            onTapped: screen.app.reportClosesVarianceOnly()
        }
        Btn {
            width: 88; height: 48; size: 16
            enabled: !!(screen.r.filtered)
            text: "Reset"
            onTapped: screen.app.reportClosesResetFilters()
        }
    }

    // Column headers
    Item {
        x: 8
        y: 184
        width: 1008
        height: 26
        Label { x: 8; width: 224; font.pixelSize: 16; font.bold: true; color: "#1f3b57"; text: "Date" }
        Label { x: 240; width: 150; font.pixelSize: 16; font.bold: true; color: "#1f3b57"; text: "Admin" }
        Label { x: 398; width: 136; horizontalAlignment: Text.AlignRight; font.pixelSize: 16; font.bold: true; color: "#1f3b57"; text: "Expected" }
        Label { x: 542; width: 136; horizontalAlignment: Text.AlignRight; font.pixelSize: 16; font.bold: true; color: "#1f3b57"; text: "Counted" }
        Label { x: 686; width: 170; horizontalAlignment: Text.AlignRight; font.pixelSize: 16; font.bold: true; color: "#1f3b57"; text: "Over / short" }
        Label { x: 876; width: 124; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 16; font.bold: true; color: "#1f3b57"; text: "Z-report" }
    }
    Rectangle { x: 8; y: 212; width: 1008; height: 1; color: "#6e7781" }

    Label {
        x: 16
        y: 232
        visible: (screen.r.rows || []).length === 0
        font.pixelSize: 18
        color: "#4a545e"
        text: screen.r.filtered ? "No matching day closes." : "No day closes recorded yet."
    }

    Column {
        x: 8
        y: 214
        Repeater {
            model: screen.r.rows || []
            Rectangle {
                width: 1008
                height: 54
                color: index % 2 ? "#e6eaee" : "transparent"
                MouseArea {
                    anchors.fill: parent
                    onClicked: screen.app.reportOpenClose(modelData.id)
                }
                Label { x: 8; width: 224; height: 54; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: 18; text: modelData.when }
                Label { x: 240; width: 150; height: 54; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: 18; text: modelData.admin }
                Label { x: 398; width: 136; height: 54; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; text: modelData.expected }
                Label { x: 542; width: 136; height: 54; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; text: modelData.counted }
                Label {
                    x: 686; width: 170; height: 54
                    horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                    font.pixelSize: 18; font.bold: !!modelData.hasVariance
                    color: modelData.hasVariance ? "#a3261b" : "#16202a"
                    text: modelData.difference
                }
                Btn {
                    x: 876; y: 3; width: 124; height: 48
                    size: 16
                    text: "Z-report"
                    onTapped: screen.app.reportOpenClose(modelData.id)
                }
            }
        }
    }

    Rectangle { x: 8; y: 594; width: 1008; height: 1; color: "#6e7781" }

    // Summary & status row
    Item {
        x: 8
        y: 602
        width: 1008
        height: 40
        Label { x: 8; width: 380; height: 40; verticalAlignment: Text.AlignVCenter; font.pixelSize: 18; font.bold: true; text: "Total (" + (screen.r.totalLabel || "0 closes") + ")" }
        Label {
            x: 686; width: 170; height: 40
            horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
            font.pixelSize: 18; font.bold: true
            color: screen.r.hasTotalVariance ? "#a3261b" : "#16202a"
            text: screen.r.totalDifference || "$0.00"
        }
    }
    Label {
        x: 16
        y: 648
        width: 992
        height: 36
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: 16
        font.bold: !!screen.v.message
        color: screen.v.message ? (screen.v.messageGood ? "#14633f" : "#a3261b") : "#4a545e"
        text: screen.v.message || screen.r.unfinished || "Tap any close row to view or reprint its Z-report."
    }

    Pager {
        x: 8; y: 696; barHeight: 64; buttonWidth: 144; labelWidth: 168
        page: screen.r.page || 0
        pages: screen.r.pages || 1
        onTurned: function(delta) { screen.app.reportTurn(delta) }
    }
    Btn { x: 696; y: 696; width: 320; height: 64; primary: true; size: 20; text: "Export CSV"; onTapped: screen.app.reportExport() }
}
