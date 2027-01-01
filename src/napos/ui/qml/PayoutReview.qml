pragma ComponentBehavior: Bound
import QtQuick

// Everything about one payout, to read back before it is paid.
Item {
    required property Controller app
    id: screen
    property var st: screen.app.status
    property var p: screen.app.payouts.view
    property var lines: p.lines || []
    property int pageSize: 5
    property int linePage: 0
    property int linePages: Math.max(1, Math.ceil(lines.length / pageSize))
    onLinesChanged: linePage = 0
    Column {
        x: 24; y: 132; width: 976; spacing: 8
        Label { width: 976; font.pixelSize: Theme.fontH1; font.bold: true; text: (screen.p.payee || "") + "  (" + (screen.p.kind || "") + ")" }
        Label { font.pixelSize: Theme.fontHero; font.bold: true; text: screen.p.paid || "" }
        Label { visible: text !== ""; font.pixelSize: Theme.fontHeading; text: screen.p.sum || "" }
        Label { visible: text !== ""; font.pixelSize: Theme.fontLg; color: Theme.textMuted; text: screen.p.exact || "" }
        Label { font.pixelSize: Theme.fontHeading; text: "Paid from: " + (screen.p.source || "") }
        Label { visible: !!screen.p.note; width: 976; font.pixelSize: Theme.fontLg; text: "Note: " + (screen.p.note || "") }
        Column {
            width: 976
            spacing: 4
            Repeater {
                model: screen.lines.slice(screen.linePage * screen.pageSize, (screen.linePage + 1) * screen.pageSize)
                Label { required property var modelData; width: 976; text: modelData }
            }
        }
    }
    Pager {
        x: 24; y: 536; barHeight: 52
        visible: screen.lines.length > screen.pageSize
        page: screen.linePage
        pages: screen.linePages
        onTurned: function(delta) {
            screen.linePage = Math.max(0, Math.min(screen.linePage + delta, screen.linePages - 1))
        }
    }
    Label { x: 24; y: 600; width: 976; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.st.message || screen.p.warning || "" }
    // Not where Review was, so a double tap cannot pay unread.
    Btn { x: 8; y: 688; width: 440; height: 72; primary: true; size: 24; text: "Pay out " + (screen.p.paid || ""); enabled: !!screen.p.ready; onTapped: screen.app.payouts.payoutConfirm() }
    Btn { x: 456; y: 688; width: 160; height: 72; text: "Change"; onTapped: screen.app.payouts.payoutChange() }
}
