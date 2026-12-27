import QtQuick

Rectangle {
    id: screen
    objectName: "nameScreen"
    property var n: app.view.naming
    color: "#eef1f4"
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched
    Header { title: screen.n.title || ""; admin: !!screen.n.admin }
    Rectangle {
        x: 16; y: 80; width: 992; height: 72; radius: 8; color: "white"; border.color: "#8b949e"
        Label { x: 16; width: 960; elide: Text.ElideLeft; anchors.verticalCenter: parent.verticalCenter; font.pixelSize: 32; text: (screen.n.text || "") + "|" }
    }
    Label { x: 16; y: 168; width: 992; color: screen.n.message ? "#a3261b" : "#4a545e"; font.bold: !!screen.n.message; text: screen.n.message || screen.n.hint || "" }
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
                    Btn { width: keyRow.keyWidth; height: 72; size: 26; text: screen.n.upper ? modelData.toUpperCase() : modelData; onTapped: app.nameKey(modelData) }
                }
            }
        }
    }
    Row {
        x: 16; y: 660; spacing: 10
        Btn { width: 136; height: 80; text: "Cancel"; onTapped: app.nameCancel() }
        Btn { width: 136; height: 80; selected: !!screen.n.shift; text: "Shift"; onTapped: app.nameShift() }
        Btn { width: 246; height: 80; text: "Space"; onTapped: app.nameKey(" ") }
        Btn { width: 136; height: 80; text: "Clear"; onTapped: app.nameClear() }
        Btn { width: 136; height: 80; size: 26; text: "\u232b"; onTapped: app.nameBack() }
        Btn { width: 152; height: 80; primary: true; size: 24; text: "OK"; onTapped: app.nameOk() }
    }
}
