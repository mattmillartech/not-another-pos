pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: screen
    required property var app
    property var l: screen.app.view.lock
    color: "#eef1f4"
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched
    Header { app: screen.app; title: "Locked" }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 80
        spacing: 12
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 28; wrapMode: Text.WordWrap; text: screen.l.title || "" }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: "#5b6670"; text: screen.l.hint || "" }
        Label { width: 328; height: 44; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 32; text: screen.l.dots || "" }
        Grid {
            columns: 3
            spacing: 8
            Repeater {
                model: ["7", "8", "9", "4", "5", "6", "1", "2", "3", "back", "0", "OK"]
                Btn {
                    required property var modelData
                    width: 104
                    height: 72
                    size: 26
                    primary: modelData === "OK"
                    text: modelData === "back" ? "\u232b" : modelData
                    onTapped: modelData === "back" ? screen.app.lockBack() : modelData === "OK" ? screen.app.lockOk() : screen.app.lockKey(modelData)
                }
            }
        }
        Btn { width: 328; height: 64; text: screen.l.cancel || "Cancel"; onTapped: screen.app.lockCancel() }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: "#a3261b"; font.bold: true; wrapMode: Text.WordWrap; text: screen.l.message || screen.app.view.message }
    }
}
