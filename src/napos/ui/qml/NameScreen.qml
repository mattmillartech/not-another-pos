pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    required property Controller app
    id: screen
    objectName: "nameScreen"
    property var n: screen.app.view.naming
    color: Theme.canvasBg
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched
    Header { app: screen.app; title: screen.n.title || ""; admin: !!screen.n.admin }
    Rectangle {
        x: 16; y: 80; width: 816; height: 72; radius: Theme.radiusMd; color: Theme.surface; border.color: Theme.border
        TextInput {
            id: typed
            objectName: "typedText"
            property int at: screen.n.cursor || 0
            function place() { cursorPosition = at }
            x: 16; width: 784; anchors.verticalCenter: parent.verticalCenter
            readOnly: true; clip: true; font.pixelSize: Theme.fontH1; color: Theme.textPrimary
            text: screen.n.text || ""
            onAtChanged: place()
            onTextChanged: place()
            Component.onCompleted: place()
        }
        Rectangle {  // a read-only field draws no cursor of its own
            x: typed.x + typed.cursorRectangle.x; y: typed.y; width: 3; height: typed.height; color: Theme.textPrimary
        }
        MouseArea {
            anchors.fill: parent
            onPressed: function(mouse) {
                screen.forceActiveFocus()
                screen.app.nameCursor(typed.positionAt(mouse.x - typed.x, typed.height / 2))
            }
        }
    }
    Btn { x: 840; y: 80; width: 80; height: 72; size: 30; text: "\u2190"; enabled: (screen.n.cursor || 0) > 0; onTapped: screen.app.nameStep(-1) }
    Btn { x: 928; y: 80; width: 80; height: 72; size: 30; text: "\u2192"; enabled: (screen.n.cursor || 0) < (screen.n.text || "").length; onTapped: screen.app.nameStep(1) }
    readonly property var tokenList: (screen.n && screen.n.tokens) ? screen.n.tokens : []
    readonly property bool hasTokens: screen.tokenList.length > 0
    Label { x: 16; y: 160; width: 992; font.pixelSize: screen.hasTokens ? Theme.fontSm : Theme.fontBody; color: screen.n.message ? Theme.danger : Theme.textMuted; font.bold: !!screen.n.message; text: screen.n.message || screen.n.hint || "" }
    Row {
        id: tokenPickerRow
        objectName: "identityFieldPickerRow"
        visible: screen.hasTokens
        x: 16
        y: 186
        width: 992
        spacing: 8
        Label {
            width: 112
            anchors.verticalCenter: parent.verticalCenter
            font.pixelSize: Theme.fontSm
            font.bold: true
            color: Theme.textSecondary
            text: "Insert field:"
        }
        Repeater {
            model: screen.tokenList
            Btn {
                required property var modelData
                objectName: "fieldTokenBtn_" + modelData.key
                width: 138
                height: 48
                size: Theme.fontSm
                selected: !!modelData.available
                text: modelData.label
                note: modelData.available ? "Set" : "Optional"
                onTapped: screen.app.nameInsert(modelData.token)
            }
        }
    }
    Column {
        x: 16
        y: screen.hasTokens ? 246 : 220
        width: 992
        spacing: screen.hasTokens ? 8 : 10
        Repeater {
            model: screen.n.purpose === "network_printer"
                ? ["1234567890", "qwertyuiop", "asdfghjkl'", "zxcvbnm,.-", ":/[]"]
                : ["1234567890", "qwertyuiop", "asdfghjkl'", "zxcvbnm,.-", "&()/#@$%:_+"]
            Row {
                required property var modelData
                id: keyRow
                property int keyWidth: modelData.length > 10 ? 81 : 90
                spacing: 10
                anchors.horizontalCenter: parent.horizontalCenter
                Repeater {
                    model: keyRow.modelData.split("")
                    Btn { required property var modelData; width: keyRow.keyWidth; height: screen.hasTokens ? 68 : 72; size: 26; text: screen.n.upper ? modelData.toUpperCase() : modelData; onTapped: screen.app.nameKey(modelData) }
                }
            }
        }
    }
    Row {
        x: 16; y: 660; spacing: 10
        Btn { width: 116; height: 80; text: "Cancel"; onTapped: screen.app.nameCancel() }
        Btn {
            objectName: "capsLockBtn"
            width: 128; height: 80
            selected: !!screen.n.capsLock
            text: "Caps Lock"
            note: screen.n.capsLock ? "ON" : "OFF"
            onTapped: screen.app.nameCapsLock()
        }
        Btn {
            objectName: "shiftBtn"
            width: 108; height: 80
            selected: !!screen.n.shift
            text: "Shift"
            onTapped: screen.app.nameShift()
        }
        Btn { width: 208; height: 80; text: "Space"; onTapped: screen.app.nameKey(" ") }
        Btn { width: 116; height: 80; text: "Clear"; onTapped: screen.app.nameClear() }
        Btn { width: 116; height: 80; size: 26; text: "\u232b"; onTapped: screen.app.nameBack() }
        Btn { width: 140; height: 80; primary: true; size: 24; text: "OK"; onTapped: screen.app.nameOk() }
    }
}
