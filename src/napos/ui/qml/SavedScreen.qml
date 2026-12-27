import QtQuick

Item {
    property var v: app.view
    Header { title: v.shop + "  \u00b7  " + v.clerk }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 140
        spacing: 20
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 36; text: "Saved  \u00b7  Receipt " + (v.saved.receipt || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 24; text: "Total " + (v.saved.total || "") }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: 72; font.bold: true; text: "Change " + (v.saved.change || "") }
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
