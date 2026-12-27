pragma ComponentBehavior: Bound
import QtQuick

// A report on screen, a page at a time, with its total and what that adds up to.
Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var r: screen.v.reports || ({})
    property var heads: screen.r.heads || []
    property int count: Math.max(screen.heads.length - 1, 1)
    property int cellWidth: Math.min(132, Math.floor(700 / screen.count))
    property int nameWidth: 1000 - screen.cellWidth * screen.count

    Label { x: 12; y: 64; width: 500; font.pixelSize: 24; font.bold: true; text: screen.r.title || "" }
    Label { x: 12; y: 96; width: 500; height: 22; font.pixelSize: 16; color: "#4a545e"; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12; text: screen.r.when || "" }
    Label {
        x: 520; y: 62; width: 492; height: 58
        wrapMode: Text.WordWrap; fontSizeMode: Text.Fit; minimumPixelSize: 12; font.pixelSize: 16
        font.bold: !!screen.r.problem || !!screen.v.message
        color: screen.r.problem || (screen.v.message && !screen.v.messageGood) ? "#a3261b" : screen.v.message ? "#14633f" : "#4a545e"
        text: screen.r.problem || screen.v.message || [screen.r.notes, screen.r.unfinished].filter(Boolean).join(" ")
    }

    component Line: Item {
        id: line
        property var row: ({})
        property bool strong: false
        width: 1008; height: 44
        Label { x: 4; y: line.row.below ? 3 : 0; height: line.row.below ? 22 : 44; verticalAlignment: Text.AlignVCenter; width: screen.nameWidth - 12; font.pixelSize: 17; font.bold: line.strong; text: line.row.name || "" }
        Label { x: 4; y: 24; width: screen.nameWidth - 12; font.pixelSize: 14; color: "#4a545e"; text: line.row.below || "" }
        Repeater {
            model: line.row.cells || []
            Label {
                required property int index
                required property var modelData
                x: screen.nameWidth + index * screen.cellWidth; width: screen.cellWidth - 6; height: 44
                horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                font.pixelSize: 17; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; font.bold: line.strong
                text: modelData
            }
        }
    }

    Repeater {
        model: screen.heads
        Label {
            required property int index
            required property var modelData
            x: index === 0 ? 12 : 8 + screen.nameWidth + (index - 1) * screen.cellWidth
            y: 126; width: index === 0 ? screen.nameWidth - 12 : screen.cellWidth - 6
            horizontalAlignment: index === 0 ? Text.AlignLeft : Text.AlignRight
            font.pixelSize: 16; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 11; font.bold: true; color: "#1f3b57"; text: modelData
        }
    }
    Rectangle { x: 8; y: 150; width: 1008; height: 1; color: "#8b949e" }
    Label { x: 12; y: 168; visible: (screen.r.rows || []).length === 0; text: "Nothing in these days." }
    Column {
        x: 8; y: 152
        Repeater {
            model: screen.r.rows || []
            Rectangle {
                id: tableRow
                required property int index
                required property var modelData
                width: 1008; height: 44
                color: tableRow.index % 2 ? "#e6eaee" : "transparent"
                Line { row: tableRow.modelData }
            }
        }
    }
    Rectangle { x: 8; y: 550; width: 1008; height: 1; color: "#8b949e" }
    Line { x: 8; y: 552; strong: true; row: screen.r.total || ({}) }

    // Down one column, then the other. What does not fit is on further pages, so that all of it can be read.
    Grid {
        id: sums
        property bool paged: (screen.r.linePages || 1) > 1
        property int lineWidth: sums.paged ? 424 : 488
        x: 12; y: 602; columnSpacing: 24; rowSpacing: 1; rows: 4; flow: Grid.TopToBottom
        Repeater {
            model: screen.r.lines || []
            Item {
                id: summaryLine
                required property var modelData
                width: sums.lineWidth; height: 22
                Label { width: summaryLine.width - 112; font.pixelSize: 16; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 13; color: "#4a545e"; text: summaryLine.modelData.label }
                Label { x: summaryLine.width - 108; width: 108; horizontalAlignment: Text.AlignRight; font.pixelSize: 16; text: summaryLine.modelData.amount }
            }
        }
    }
    Btn { x: 904; y: 604; width: 112; height: 84; visible: sums.paged; size: 16; text: "More\n" + ((screen.r.linePage || 0) + 1) + " of " + screen.r.linePages; onTapped: screen.app.reportMoreLines() }

    Btn { x: 496; y: 696; width: 112; height: 64; text: "Change"; onTapped: screen.app.reportChange() }
    Pager {
        x: 8; y: 696; barHeight: 64; buttonWidth: 144; labelWidth: 168
        page: screen.r.page || 0
        pages: screen.r.pages || 1
        onTurned: function(delta) { screen.app.reportTurn(delta) }
    }
    Btn { x: 696; y: 696; width: 320; height: 64; primary: true; size: 20; text: "Export CSV"; onTapped: screen.app.reportExport() }
}
