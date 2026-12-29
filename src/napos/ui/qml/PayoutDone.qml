pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: screen
    property var d: screen.app.payouts.view.done || ({})
    Column {
        x: 62; y: 180; width: 900; spacing: 20
        Label { width: 900; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontHeading; text: screen.d.title || "" }
        Label { width: 900; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontDisplayMd; font.bold: true; text: screen.d.do || "" }
        Label { width: 900; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontHeading; font.bold: true; color: screen.d.failed ? Theme.danger : Theme.textPrimary; text: screen.d.drawer || "" }
    }
    // Below every passcode button, so that a second tap on OK does not take this away unread.
    Btn { x: 348; y: 640; width: 328; height: 72; primary: true; text: "Done"; onTapped: screen.app.payouts.payoutDone() }
}
