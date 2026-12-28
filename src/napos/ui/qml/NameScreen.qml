import QtQuick

Rectangle {
    required property var app
    id: screen
    objectName: "nameScreen"
    property var n: screen.app.view.naming
    color: Theme.canvasBg
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched
    Header { app: screen.app; title: screen.n.title || ""; admin: !!screen.n.admin }
    Rectangle {
        x: 16; y: 80; width: 992; height: 72; radius: Theme.radiusMd; color: Theme.surface; border.color: Theme.border
        Label { x: 16; width: 960; elide: Text.ElideLeft; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: Theme.fontH1; text: (screen.n.text || "") + "|" }
    }
    Label { x: 16; y: 168; width: 992; color: screen.n.message ? Theme.danger : Theme.textMuted; font.bold: !!screen.n.message; text: screen.n.message || screen.n.hint || "" }
    Column {
        x: 16; y: 220; width: 992; spacing: 10
        Repeater {
            model: ["1234567890", "qwertyuiop", "asdfghjkl'", "zxcvbnm,.-", "&()/#@$%:_+"]
            Row {
                id: keyRow
                property int keyWidth: modelData.length > 10 ? 81 : 90
                spacing: 10
                anchors.horizontalCenter: parent.horizontalCenter
                Repeater {
                    model: modelData.split("")
                    Btn { width: keyRow.keyWidth; height: 72; size: 26; text: screen.n.upper ? modelData.toUpperCase() : modelData; onTapped: screen.app.nameKey(modelData) }
                }
            }
        }
    }
    Row {
        x: 16; y: 660; spacing: 10
        Btn { width: 136; height: 80; text: "Cancel"; onTapped: screen.app.nameCancel() }
        Btn { width: 136; height: 80; selected: !!screen.n.shift; text: "Shift"; onTapped: screen.app.nameShift() }
        Btn { width: 246; height: 80; text: "Space"; onTapped: screen.app.nameKey(" ") }
        Btn { width: 136; height: 80; text: "Clear"; onTapped: screen.app.nameClear() }
        Btn { width: 136; height: 80; size: 26; text: "\u232b"; onTapped: screen.app.nameBack() }
        Btn { width: 152; height: 80; primary: true; size: 24; text: "OK"; onTapped: screen.app.nameOk() }
    }
}
