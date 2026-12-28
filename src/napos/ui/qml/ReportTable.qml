import QtQuick

// A report on screen, a page at a time, with its total and what that adds up to.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var r: v.reports || ({})
    property var heads: r.heads || []
    property int count: Math.max(heads.length - 1, 1)
    property int cellWidth: Math.min(132, Math.floor(700 / count))
    property int nameWidth: 1000 - cellWidth * count

    Label { x: 12; y: 120; width: 500; font.pixelSize: 22; font.bold: true; text: screen.r.title || "" }
    Label { x: 12; y: 148; width: 500; height: 22; font.pixelSize: 16; color: "#4a545e"; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12; text: screen.r.when || "" }
    Label {
        x: 520; y: 118; width: 492; height: 54
        wrapMode: Text.WordWrap; fontSizeMode: Text.Fit; minimumPixelSize: 12; font.pixelSize: 16
        font.bold: !!screen.r.problem || !!screen.v.message
        color: screen.r.problem || (screen.v.message && !screen.v.messageGood) ? "#a3261b" : screen.v.message ? "#14633f" : "#4a545e"
        text: screen.r.problem || screen.v.message || [screen.r.notes, screen.r.unfinished].filter(Boolean).join(" ")
    }

    component Line: Item {
        id: line
        property var row: ({})
        property bool strong: false
        width: 1008; height: 38
        Label { x: 4; y: line.row.below ? 1 : 0; height: line.row.below ? 20 : 38; verticalAlignment: Text.AlignVCenter; width: screen.nameWidth - 12; font.pixelSize: line.row.below ? 16 : 17; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 13; font.bold: line.strong; text: line.row.name || "" }
        Label { x: 4; y: 21; width: screen.nameWidth - 12; font.pixelSize: 13; color: "#4a545e"; text: line.row.below || "" }
        Repeater {
            model: line.row.cells || []
            Label {
                x: screen.nameWidth + index * screen.cellWidth; width: screen.cellWidth - 6; height: 38
                horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                font.pixelSize: 17; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; font.bold: line.strong
                text: modelData
            }
        }
    }

    Repeater {
        model: screen.heads
        Label {
            x: index === 0 ? 12 : 8 + screen.nameWidth + (index - 1) * screen.cellWidth
            y: 176; width: index === 0 ? screen.nameWidth - 12 : screen.cellWidth - 6
            horizontalAlignment: index === 0 ? Text.AlignLeft : Text.AlignRight
            font.pixelSize: 16; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 11; font.bold: true; color: "#1f3b57"; text: modelData
        }
    }
    Rectangle { x: 8; y: 198; width: 1008; height: 1; color: "#8b949e" }
    Label { x: 12; y: 212; visible: (screen.r.rows || []).length === 0; text: "Nothing in these days." }
    Column {
        x: 8; y: 200
        Repeater {
            model: screen.r.rows || []
            Rectangle {
                width: 1008; height: 38
                color: index % 2 ? "#e6eaee" : "transparent"
                Line { row: modelData }
            }
        }
    }
    Rectangle { x: 8; y: 544; width: 1008; height: 1; color: "#8b949e" }
    Line { x: 8; y: 546; strong: true; row: screen.r.total || ({}) }

    // Down one column, then the other. What does not fit is on further pages, so that all of it can be read.
    Grid {
        id: sums
        property bool paged: (screen.r.linePages || 1) > 1
        property int lineWidth: paged ? 424 : 488
        x: 12; y: 600; columnSpacing: 24; rowSpacing: 1; rows: 4; flow: Grid.TopToBottom
        Repeater {
            model: screen.r.lines || []
            Item {
                width: sums.lineWidth; height: 22
                Label { width: parent.width - 112; font.pixelSize: 16; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 13; color: "#4a545e"; text: modelData.label }
                Label { x: parent.width - 108; width: 108; horizontalAlignment: Text.AlignRight; font.pixelSize: 16; text: modelData.amount }
            }
        }
    }
    Btn { x: 904; y: 602; width: 112; height: 84; visible: sums.paged; size: 16; text: "More\n" + ((screen.r.linePage || 0) + 1) + " of " + screen.r.linePages; onTapped: screen.app.reportMoreLines() }

    Btn { x: 496; y: 696; width: 112; height: 64; text: "Change"; onTapped: screen.app.reportChange() }
    Pager {
        x: 8; y: 696; barHeight: 64; buttonWidth: 144; labelWidth: 168
        page: screen.r.page || 0
        pages: screen.r.pages || 1
        onTurned: function(delta) { screen.app.reportTurn(delta) }
    }
    Btn { x: 696; y: 696; width: 320; height: 64; primary: true; size: 20; text: "Export CSV"; onTapped: screen.app.reportExport() }
}
