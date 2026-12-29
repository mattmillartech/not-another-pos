import QtQuick

Grid {
    required property var app
    id: keypad
    columns: 3
    spacing: 8
    property int keyWidth: 104
    property int keyHeight: 72
    property string bottomLeftKey: "."
    property string bottomRightKey: "back"
    property bool allowDecimal: true
    property bool bottomRightPrimary: false
    property bool bottomRightEnabled: true
    property bool keysEnabled: true
    property var keyHandler: null
    Repeater {
        model: ["7", "8", "9", "4", "5", "6", "1", "2", "3", keypad.bottomLeftKey, "0", keypad.bottomRightKey]
        Item {
            width: keypad.keyWidth
            height: keypad.keyHeight
            readonly property bool blank: index === 9 && !keypad.allowDecimal && keypad.bottomLeftKey === "."
            Btn {
                anchors.fill: parent
                visible: !parent.blank
                size: 26
                primary: index === 11 && keypad.bottomRightPrimary
                enabled: !parent.blank && keypad.keysEnabled && (index !== 11 || keypad.bottomRightEnabled)
                text: modelData === "back" ? "\u232b" : modelData
                onTapped: keypad.keyHandler ? keypad.keyHandler(modelData) : keypad.app.key(modelData)
            }
        }
    }
}
