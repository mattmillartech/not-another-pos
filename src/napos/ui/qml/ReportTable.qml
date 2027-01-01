pragma ComponentBehavior: Bound
import QtQuick

// A report on screen, a page at a time, with its total and what that adds up to.
Item {
    required property Controller app
    id: screen
    property var r: screen.app.reports.view
    property var st: screen.app.status
    property var heads: r.heads || []
    property int count: Math.max(heads.length - 1, 1)
    property int cellWidth: Math.min(132, Math.floor(700 / count))
    property int nameWidth: 1000 - cellWidth * count

    Label { x: 12; y: 64; width: 500; font.pixelSize: Theme.fontHeading; font.bold: true; text: screen.r.title || "" }
    Label { x: 12; y: 96; width: 500; height: 22; font.pixelSize: Theme.fontMd; color: Theme.textMuted; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12; text: screen.r.when || "" }
    Label {
        x: 520; y: 62; width: 492; height: 58
        wrapMode: Text.WordWrap; fontSizeMode: Text.Fit; minimumPixelSize: 12; font.pixelSize: Theme.fontMd
        font.bold: !!screen.r.problem || !!screen.st.message
        color: screen.r.problem || (screen.st.message && !screen.st.messageGood) ? Theme.danger : screen.st.message ? Theme.primary : Theme.textMuted
        text: screen.r.problem || screen.st.message || [screen.r.notes, screen.r.unfinished].filter(Boolean).join(" ")
    }

    component Line: Item {
        id: line
        property var row: ({})
        property bool strong: false
        width: 1008; height: 42
        Label { x: 4; y: line.row.below ? 2 : 0; height: line.row.below ? 20 : 42; verticalAlignment: Text.AlignVCenter; width: screen.nameWidth - 12; font.pixelSize: Theme.fontMd; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 13; font.bold: line.strong; text: line.row.name || "" }
        Label { x: 4; y: 22; width: screen.nameWidth - 12; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: line.row.below || "" }
        Repeater {
            model: line.row.cells || []
            Label {
                required property var modelData
                required property int index
                x: screen.nameWidth + index * screen.cellWidth; width: screen.cellWidth - 6; height: 42
                horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                font.pixelSize: Theme.fontMd; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; font.bold: line.strong
                text: modelData
            }
        }
    }

    Repeater {
        model: screen.heads
        Label {
            required property var modelData
            required property int index
            x: index === 0 ? 12 : 8 + screen.nameWidth + (index - 1) * screen.cellWidth
            y: 120; width: index === 0 ? screen.nameWidth - 12 : screen.cellWidth - 6; height: 30
            horizontalAlignment: index === 0 ? Text.AlignLeft : Text.AlignRight; verticalAlignment: Text.AlignVCenter
            // Two lines when the column is too narrow for both words of a heading.
            wrapMode: Text.WordWrap; maximumLineCount: 2; lineHeight: 0.85
            font.pixelSize: Theme.fontMd; fontSizeMode: Text.Fit; minimumPixelSize: 11; font.bold: true; color: Theme.selected; text: modelData
        }
    }
    Rectangle { x: 8; y: 148; width: 1008; height: 1; color: Theme.border }
    Label { x: 12; y: 168; visible: (screen.r.rows || []).length === 0; text: "Nothing in these days." }
    Column {
        x: 8; y: 150
        Repeater {
            model: screen.r.rows || []
            Rectangle {
                id: delegateItem
                required property var modelData
                required property int index
                width: 1008; height: 42
                color: index % 2 ? Theme.surfaceRowAlt : "transparent"
                Line { row: delegateItem.modelData }
            }
        }
    }
    Rectangle { x: 8; y: 530; width: 1008; height: 1; color: Theme.border }
    Line { x: 8; y: 532; strong: true; row: screen.r.total || ({}) }

    // Down one column, then the other. What does not fit is on further pages, so that all of it can be read.
    Rectangle {
        objectName: "reportSummaryFrame"
        x: 8; y: 580; width: 1008; height: 102
        radius: Theme.radiusMd
        color: Theme.surface
        border.color: Theme.borderSubtle
        visible: (screen.r.lines || []).length > 0
        Grid {
            id: sums
            property bool paged: (screen.r.linePages || 1) > 1
            property int lineWidth: paged ? 420 : 480
            x: 12; y: 5; columnSpacing: 24; rowSpacing: 1; rows: 4; flow: Grid.TopToBottom
            Repeater {
                model: screen.r.lines || []
                Item {
                    id: delegateItem2
                    required property var modelData
                    width: sums.lineWidth; height: 22
                    Label { width: parent.width - 112; font.pixelSize: Theme.fontMd; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 13; color: Theme.textMuted; text: delegateItem2.modelData.label }
                    Label { x: parent.width - 108; width: 108; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; text: delegateItem2.modelData.amount }
                }
            }
        }
        Btn { x: 890; y: 9; width: 108; height: 84; visible: sums.paged; size: 16; text: "More\n" + ((screen.r.linePage || 0) + 1) + " of " + screen.r.linePages; onTapped: screen.app.reports.reportMoreLines() }
    }

    Pager {
        x: 8; y: 696; barHeight: 64; buttonWidth: 144; labelWidth: 168
        page: screen.r.page || 0
        pages: screen.r.pages || 1
        onTurned: function(delta) { screen.app.reports.reportTurn(delta) }
    }
    Btn { x: 696; y: 696; width: 320; height: 64; primary: true; size: 20; text: "Export CSV"; onTapped: screen.app.reports.reportExport() }
}
