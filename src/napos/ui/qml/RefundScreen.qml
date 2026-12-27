import QtQuick

Item {
    property var v: app.view
    property var r: v.refund
    Header { title: "Refund  \u00b7  sale 1000, paid by cash" }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }
    Column {
        x: 8
        y: 64
        spacing: 8
        Repeater {
            model: r.rows
            Rectangle {
                width: 600
                height: 116
                radius: 8
                color: "white"
                border.color: "#c3cad1"
                property int row: index
                Label { x: 12; y: 10; font.bold: true; text: modelData.name }
                Label { x: 12; y: 38; color: "#4a545e"; text: modelData.sold + " sold" }
                Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 10; font.pixelSize: 24; text: modelData.amount }
                Row {
                    x: 250
                    y: 52
                    spacing: 8
                    Btn { width: 64; height: 56; size: 26; text: "\u2212"; onTapped: app.refundStep(row, -1) }
                    Btn { width: 80; height: 56; size: 24; text: modelData.back }
                    Btn { width: 64; height: 56; size: 26; text: "+"; onTapped: app.refundStep(row, 1) }
                    Btn { width: 96; height: 56; text: "All"; onTapped: app.refundStep(row, 99) }
                }
            }
        }
        Row {
            spacing: 8
            Btn { width: 296; height: 64; text: "Everything"; onTapped: app.refundAll(true) }
            Btn { width: 296; height: 64; text: "Clear"; onTapped: app.refundAll(false) }
        }
    }
    Column {
        x: 624
        y: 80
        spacing: 16
        Label { font.pixelSize: 24; text: "Give back" }
        Label { font.pixelSize: 64; font.bold: true; text: r.give }
        Label { text: "in cash" }
        Label { color: "#4a545e"; text: "Customer keeps " + r.keep + " of goods" }
        Btn { width: 380; height: 64; text: "Reason: choose"; enabled: false }
        Btn { width: 380; height: 72; primary: true; size: 22; text: "Review"; enabled: false }
        Label { width: 380; wrapMode: Text.WordWrap; color: "#4a545e"; text: "The demo stops here: refunds are not saved yet." }
    }
}
