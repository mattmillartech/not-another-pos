pragma ComponentBehavior: Bound
import QtQuick

// What each way of paying gained or lost through corrections, all of them, over the close screen.
Item {
    id: list
    property var ways: []
    property var entries: []
    property string note: ""
    property string mode: "totals"
    property int page: 0
    readonly property int perPage: 24
    readonly property int entriesPerPage: 6
    readonly property int pages: mode === "totals"
        ? Math.max(1, Math.ceil(ways.length / perPage))
        : Math.max(1, Math.ceil(entries.length / entriesPerPage))
    signal done()
    onVisibleChanged: if (visible) { mode = "totals"; page = 0 }
    y: 56
    width: 1024
    height: 712

    Label { x: 24; y: 20; font.pixelSize: Theme.fontHeading; font.bold: true; text: "Payments corrected" }
    Row {
        x: 704
        y: 12
        spacing: 8
        Btn {
            width: 144
            height: 48
            size: 16
            selected: list.mode === "totals"
            text: "Totals"
            onTapped: { list.mode = "totals"; list.page = 0 }
        }
        Btn {
            width: 144
            height: 48
            size: 16
            selected: list.mode === "by_sale"
            text: "By sale"
            onTapped: { list.mode = "by_sale"; list.page = 0 }
        }
    }
    Label {
        x: 24
        y: 68
        width: 976
        wrapMode: Text.WordWrap
        font.pixelSize: Theme.fontBody
        color: Theme.textMuted
        text: list.note || (list.mode === "totals" ? "What each way of paying gained or lost by corrections." : "Each payment correction recorded in this day.")
    }

    // Totals view (per-method net deltas)
    Label { x: 24; y: 120; visible: list.mode === "totals" && list.ways.length === 0; font.pixelSize: Theme.fontBody; text: "No change in the totals by way of paying." }
    Grid {
        visible: list.mode === "totals"
        x: 24
        y: 120
        rows: 12
        flow: Grid.TopToBottom
        columnSpacing: 40
        Repeater {
            model: list.mode === "totals" ? list.ways.slice(list.page * list.perPage, (list.page + 1) * list.perPage) : []
            Item {
                id: delegateItem
                required property var modelData
                width: 468
                height: 40
                Label { width: 320; height: 40; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.way }
                Label { x: 328; width: 140; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; text: delegateItem.modelData.amount }
                Rectangle { y: 39; width: 468; height: 1; color: Theme.borderSubtle }
            }
        }
    }

    // By sale view (paged per-sale audit entries)
    Label { x: 24; y: 120; visible: list.mode === "by_sale" && list.entries.length === 0; font.pixelSize: Theme.fontBody; text: "No payment corrections recorded." }
    Column {
        visible: list.mode === "by_sale"
        x: 24
        y: 120
        width: 976
        spacing: 8
        Repeater {
            model: list.mode === "by_sale" ? list.entries.slice(list.page * list.entriesPerPage, (list.page + 1) * list.entriesPerPage) : []
            Item {
                id: delegateItem2
                required property var modelData
                width: 976
                height: 74
                Label { y: 6; width: 240; height: 28; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; font.bold: true; text: delegateItem2.modelData.sale + "  \u00b7  " + delegateItem2.modelData.when }
                Label { x: 248; y: 6; width: 728; height: 28; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontMd; font.bold: true; text: delegateItem2.modelData.change }
                Label { y: 38; width: 580; height: 28; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: delegateItem2.modelData.reason }
                Label { x: 596; y: 38; width: 380; height: 28; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: delegateItem2.modelData.by }
                Rectangle { y: 73; width: 976; height: 1; color: Theme.borderSubtle }
            }
        }
    }

    Pager {
        x: 24
        y: 632
        visible: list.pages > 1
        page: list.page
        pages: list.pages
        onTurned: function(delta) { list.page = Math.max(0, Math.min(list.page + delta, list.pages - 1)) }
    }
    Btn { x: 760; y: 632; width: 240; height: 64; text: "Close list"; onTapped: list.done() }
}
