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
        Grid {
            columns: 3
            spacing: 8
            Repeater {
                model: ["7", "8", "9", "4", "5", "6", "1", "2", "3", "back", "0", "OK"]
                Btn {
                    width: 104
                    height: 72
                    size: 26
                    primary: modelData === "OK"
                    enabled: modelData !== "OK" || !app.view.saving
                    text: modelData === "back" ? "\u232b" : modelData
                    onTapped: modelData === "back" ? app.lockBack() : modelData === "OK" ? app.lockOk() : app.lockKey(modelData)
                }
            }
        }
        Btn { width: 328; height: 64; enabled: !app.view.saving; text: l.cancel || "Cancel"; onTapped: app.lockCancel() }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: "#a3261b"; font.bold: true; wrapMode: Text.WordWrap; text: l.message || app.view.message }
    }
}
