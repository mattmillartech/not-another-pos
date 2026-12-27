pragma ComponentBehavior: Bound
import QtQuick

// Everything about one payout, to read back before it is paid.
Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var p: screen.v.payouts
    property var lines: screen.p.lines || []
    Column {
        x: 24; y: 144; width: 976; spacing: 12
        Label { width: 976; font.pixelSize: 32; font.bold: true; text: (screen.p.payee || "") + "  (" + (screen.p.kind || "") + ")" }
        Label { font.pixelSize: 64; font.bold: true; text: screen.p.paid || "" }
        Label { visible: text !== ""; font.pixelSize: 24; text: screen.p.sum || "" }
        Label { visible: text !== ""; font.pixelSize: 20; color: "#4a545e"; text: screen.p.exact || "" }
        Label { font.pixelSize: 24; text: "Paid from: " + (screen.p.source || "") }
        Label { visible: !!screen.p.note; width: 976; font.pixelSize: 20; text: "Note: " + (screen.p.note || "") }
        Repeater {
            model: screen.lines.slice(0, 5)
            Label { required property var modelData; width: 976; text: modelData }
        }
        Label { visible: screen.lines.length > 5; text: "and " + (screen.lines.length - 5) + " more" }
    }
    Label { x: 24; y: 600; width: 976; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message || screen.p.warning || "" }
    // Not where Review was, so a double tap cannot pay unread.
    Btn { x: 8; y: 688; width: 440; height: 72; primary: true; size: 24; text: "Pay out " + (screen.p.paid || ""); enabled: !!screen.p.ready; onTapped: screen.app.payoutConfirm() }
    Btn { x: 456; y: 688; width: 160; height: 72; text: "Change"; onTapped: screen.app.payoutChange() }
}
