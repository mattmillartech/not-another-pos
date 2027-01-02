pragma ComponentBehavior: Bound
import QtQuick

// Where Admin opens: one large tile for each section.
Item {
    id: screen
    required property Controller app
    property var v: screen.app.view
    property var lines: v.adminHome || ({})
    readonly property var sections: [
        { to: "admin", name: "Products" },
        { to: "refund", name: "Sales & refunds" },
        { to: "invoices", name: "Invoices" },
        { to: "payouts", name: "Payouts" },
        { to: "reports", name: "Reports & close day" },
        { to: "settings", name: "Settings" },
        { to: "customers", name: "Customers" },
        { to: "shop", name: "Shop & branding" }
    ].concat(screen.v.hasAgent ? [{ to: "agent", name: "Review changes" }] : [], [
        { to: "gift_cards", name: "Gift cards" },
        { to: "stocktake", name: "Stocktake" }
    ])

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: ""
    }
    Repeater {
        model: screen.sections
        ListRow {
            id: tile
            required property var modelData
            required property int index
            objectName: "adminTile_" + tile.modelData.to
            x: 8 + (tile.index % 3) * 340
            y: 72 + Math.floor(tile.index / 3) * 156
            width: 328
            height: 144
            accessibleName: tile.modelData.name || ""
            onTapped: screen.app.go(tile.modelData.to)
            Column {
                x: 16
                width: 296
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8
                Label {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontH2
                    font.bold: true
                    color: Theme.textPrimary
                    text: tile.modelData.name
                }
                Label {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontMd
                    color: Theme.textMuted
                    text: screen.lines[tile.modelData.to] || ""
                }
            }
        }
    }
    Message {
        objectName: "adminHomeMessage"
        app: screen.app
        x: 8
        y: 72 + Math.ceil(screen.sections.length / 3) * 156
        width: 1008
        horizontalAlignment: Text.AlignHCenter
        visible: text !== ""
    }
}
