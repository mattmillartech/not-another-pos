pragma ComponentBehavior: Bound
import QtQuick

// Unified immutable audit log: cash drawer events, payment reversals, and payment corrections.
Item {
    required property Controller app
    id: screen
    property var r: screen.app.reports.view
    property var st: screen.app.status

    // Inline touch filter bar (1008px wide, all touch targets >= 48x48px)
    Item {
        x: 8
        y: 128
        width: 1008
        height: 48

        Row {
            x: 0
            y: 0
            spacing: 4
            Repeater {
                model: [["all", "All", 56], ["today", "Today", 76], ["7d", "7 days", 78], ["30d", "30 days", 84]]
                Btn {
                    required property var modelData
                    width: modelData[2]
                    height: 48
                    size: Theme.fontMd
                    selected: (screen.r.datePreset || "all") === modelData[0]
                    text: modelData[1]
                    onTapped: screen.app.reports.reportAuditDatePreset(modelData[0])
                }
            }
        }

        Rectangle {
            x: 314
            y: 8
            width: 1
            height: 32
            color: Theme.borderSubtle
        }

        Row {
            x: 323
            y: 0
            spacing: 4
            Repeater {
                model: [["all", "All events", 104], ["drawer", "Drawer", 84], ["reversals", "Reversals", 100], ["corrections", "Corrections", 112]]
                Btn {
                    required property var modelData
                    width: modelData[2]
                    height: 48
                    size: Theme.fontMd
                    selected: (screen.r.eventType || "all") === modelData[0]
                    text: modelData[1]
                    onTapped: screen.app.reports.reportAuditEventType(modelData[0])
                }
            }
        }

        Btn {
            x: 760
            y: 0
            width: 156
            height: 48
            size: Theme.fontMd
            selected: !!(screen.r.clerk)
            enabled: !!(screen.r.hasClerks) || !!(screen.r.clerk)
            text: screen.r.clerkLabel || "Clerk: All"
            onTapped: screen.app.reports.reportAuditCycleClerk()
        }

        Btn {
            x: 924
            y: 0
            width: 84
            height: 48
            size: Theme.fontMd
            enabled: !!(screen.r.filtered)
            text: "Reset"
            onTapped: screen.app.reports.reportAuditResetFilters()
        }
    }

    // Column headers
    Item {
        x: 8
        y: 184
        width: 1008
        height: 26
        Label { x: 8; width: 196; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "When" }
        Label { x: 212; width: 508; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Event" }
        Label { x: 728; width: 136; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Clerk" }
        Label { x: 872; width: 128; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; font.bold: true; color: Theme.selected; text: "Amount" }
    }
    Rectangle { x: 8; y: 212; width: 1008; height: 1; color: Theme.border }

    Label {
        x: 16
        y: 232
        visible: (screen.r.rows || []).length === 0
        font.pixelSize: Theme.fontBody
        color: Theme.textMuted
        text: screen.r.filtered ? "No matching audit events." : "No audit events recorded yet."
    }

    Column {
        x: 8
        y: 214
        Repeater {
            model: screen.r.rows || []
            Rectangle {
                id: rowItem
                required property var modelData
                required property int index
                width: 1008
                height: 62
                color: index % 2 ? Theme.surfaceRowAlt : "transparent"

                Label {
                    x: 8
                    y: 10
                    width: 196
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textPrimary
                    text: rowItem.modelData.when
                }
                Label {
                    x: 212
                    y: 8
                    width: 208
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: Theme.textPrimary
                    text: rowItem.modelData.event
                }
                Label {
                    x: 428
                    y: 10
                    width: 284
                    horizontalAlignment: Text.AlignRight
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontSm
                    color: Theme.textMuted
                    text: rowItem.modelData.authorisedBy || ""
                }
                Label {
                    x: 212
                    y: 34
                    width: 500
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontSm
                    color: Theme.textMuted
                    text: rowItem.modelData.detail
                }
                Label {
                    x: 728
                    y: 10
                    width: 136
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textPrimary
                    text: rowItem.modelData.clerk
                }
                Label {
                    x: 872
                    y: 10
                    width: 128
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: rowItem.modelData.amountKind === "negative" ? Theme.danger
                        : rowItem.modelData.amountKind === "positive" ? Theme.primary
                        : Theme.textPrimary
                    text: rowItem.modelData.amount
                }
            }
        }
    }

    Rectangle { x: 8; y: 592; width: 1008; height: 1; color: Theme.border }

    // Summary bar
    Rectangle {
        x: 8
        y: 600
        width: 1008
        height: 44
        radius: Theme.radiusSm
        color: Theme.surface
        border.color: Theme.borderSubtle
        border.width: 1

        Label {
            x: 12
            width: 984
            height: 44
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
            font.pixelSize: Theme.fontMd
            font.bold: true
            color: Theme.textPrimary
            text: screen.r.summary || ""
        }
    }

    // Feedback / status line
    Label {
        x: 16
        y: 650
        width: 992
        height: 36
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: Theme.fontMd
        font.bold: !!screen.st.message
        color: screen.st.message ? (screen.st.messageGood ? Theme.primary : Theme.danger) : Theme.textMuted
        text: screen.st.message || screen.r.unfinished || ""
    }

    Pager {
        x: 8
        y: 696
        barHeight: 64
        buttonWidth: 144
        labelWidth: 168
        page: screen.r.page || 0
        pages: screen.r.pages || 1
        onTurned: function(delta) { screen.app.reports.reportTurn(delta) }
    }
    Btn {
        x: 696
        y: 696
        width: 320
        height: 64
        primary: true
        size: 20
        text: "Export CSV"
        onTapped: screen.app.reports.reportExport()
    }
}
