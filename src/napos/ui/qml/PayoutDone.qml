import QtQuick

Item {
    id: screen
    required property var app
    property var d: screen.app.view.payouts.done || ({})
    Column {
        x: 62; y: 180; width: 900; spacing: 20
        Label { width: 900; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: 26; text: screen.d.title || "" }
        Label { width: 900; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: 40; font.bold: true; text: screen.d.do || "" }
        Label { width: 900; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: 24; font.bold: true; color: screen.d.failed ? "#a3261b" : "#16202a"; text: screen.d.drawer || "" }
    }
    // Below every passcode button, so that a second tap on OK does not take this away unread.
    Btn { x: 348; y: 640; width: 328; height: 72; primary: true; text: "Done"; onTapped: screen.app.payoutDone() }
}
