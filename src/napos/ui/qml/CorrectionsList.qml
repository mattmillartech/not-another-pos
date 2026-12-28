import QtQuick

// What each way of paying gained or lost through corrections, all of them, over the close screen.
Item {
    id: list
    property var ways: []
    property string note: ""
    property int page: 0
    readonly property int perPage: 24
    readonly property int pages: Math.max(1, Math.ceil(ways.length / perPage))
    signal done()
    onVisibleChanged: if (visible) page = 0
    y: 56
    width: 1024
    height: 712

    Label { x: 24; y: 16; font.pixelSize: Theme.fontHeading; font.bold: true; text: "Payments corrected" }
    Label { x: 24; y: 56; width: 976; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontBody; color: Theme.textMuted; text: list.note || "What each way of paying gained or lost by corrections." }
    Label { x: 24; y: 120; visible: list.ways.length === 0; font.pixelSize: Theme.fontBody; text: "No change in the totals by way of paying." }
    Grid {
        x: 24
        y: 120
        rows: 12
        flow: Grid.TopToBottom
        columnSpacing: 40
        Repeater {
            model: list.ways.slice(list.page * list.perPage, (list.page + 1) * list.perPage)
            Item {
                width: 468
                height: 40
                Label { width: 320; height: 40; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: Theme.fontBody; text: modelData.way }
                Label { x: 328; width: 140; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontBody; text: modelData.amount }
                Rectangle { y: 39; width: 468; height: 1; color: Theme.borderSubtle }
            }
        }
    }
    Pager {
        x: 24
        y: 632
        visible: list.pages > 1
        page: list.page
        pages: list.pages
        onTurned: function(delta) { list.page += delta }
    }
    Btn { x: 760; y: 632; width: 240; height: 64; text: "Close list"; onTapped: list.done() }
}
