import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop + "  \u00b7  " + v.clerk }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 96
        spacing: 16
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Sale " + (v.saved.receipt || "") + " done" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; text: "Total " + (v.saved.total || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 64; font.bold: true; text: "Change " + (v.saved.change || "") }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: saleLines.height + 20
            visible: !!(v.saved.lines && v.saved.lines.length > 0)
            radius: 8
            color: "white"
            border.color: "#c3cad1"
            Column {
                id: saleLines
                x: 16; y: 10; width: 688; spacing: 4
                Repeater {
                    model: v.saved.lines || []
                    Label { width: 688; elide: Text.ElideRight; font.pixelSize: 16; color: "#16202a"; text: modelData }
                }
                Label { visible: !!v.saved.more; width: 688; font.pixelSize: 16; font.bold: true; text: v.saved.more || "" }
            }
        }
        Btn { anchors.horizontalCenter: parent.horizontalCenter; width: 400; height: 96; primary: true; size: 28; text: "New sale"; enabled: !v.busy; onTapped: app.newSale() }
        Rectangle {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 720
            height: 96
            radius: 8
            color: "#fff3cd"
            border.color: "#b7791f"
            border.width: 2
            visible: v.stockStale
            Label {
                x: 16
                y: 14
                width: 484
                font.pixelSize: 20
                font.bold: true
                color: "#7c4a03"
                text: "Stock counts may be out of date"
            }
            Label {
                x: 16
                y: 44
                width: 484
                font.pixelSize: 16
                color: "#4a3b18"
                elide: Text.ElideRight
                text: v.reloadError ? ("Sale is saved. Reload failed: " + v.reloadError) : "Sale is saved. Refresh stock to update counts."
            }
            Btn {
                x: 516
                y: 16
                width: 188
                height: 64
                size: 18
                enabled: !v.busy
                text: v.busy ? "Refreshing..." : "Refresh stock"
                onTapped: app.refreshProducts()
            }
        }
    }
}
