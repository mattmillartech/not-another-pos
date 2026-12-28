import QtQuick

Rectangle {
    id: componentRoot
    required property var app
    property var l: componentRoot.app.view.lock
    color: Theme.canvasBg
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched
    Header { app: componentRoot.app; title: "Locked" }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 80
        spacing: 12
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; font.pixelSize: Theme.fontH2; wrapMode: Text.WordWrap; text: l.title || "" }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: Theme.textSubtle; text: l.hint || "" }
        Label { width: 328; height: 44; horizontalAlignment: Text.AlignHCenter; font.pixelSize: Theme.fontH1; text: l.dots || "" }
        Keypad { app: componentRoot.app;
            bottomLeftKey: "back"
            bottomRightKey: "OK"
            bottomRightPrimary: true
            keyHandler: function(k) { k === "back" ? componentRoot.app.lockBack() : k === "OK" ? componentRoot.app.lockOk() : componentRoot.app.lockKey(k) }
        }
        Btn { width: 328; height: 64; text: l.cancel || "Cancel"; onTapped: componentRoot.app.lockCancel() }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: Theme.danger; font.bold: true; wrapMode: Text.WordWrap; text: l.message || componentRoot.app.view.message }
    }
}
