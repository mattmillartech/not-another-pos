import QtQuick

Rectangle {
    property var l: app.view.lock
    color: "#eef1f4"
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched
    Header { title: "Locked" }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 80
        spacing: 12
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 28; wrapMode: Text.WordWrap; text: l.title || "" }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: "#5b6670"; text: l.hint || "" }
        Label { width: 328; height: 44; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 32; text: l.dots || "" }
        Keypad {
            bottomLeftKey: "back"
            bottomRightKey: "OK"
            bottomRightPrimary: true
            keyHandler: function(k) { k === "back" ? app.lockBack() : k === "OK" ? app.lockOk() : app.lockKey(k) }
        }
        Btn { width: 328; height: 64; text: l.cancel || "Cancel"; onTapped: app.lockCancel() }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: "#a3261b"; font.bold: true; wrapMode: Text.WordWrap; text: l.message || app.view.message }
    }
}
