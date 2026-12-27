pragma ComponentBehavior: Bound
import QtQuick

Grid {
    id: keypad
    required property var app
    columns: 3
    spacing: 8
    property int keyWidth: 104
    property int keyHeight: 72
    Repeater {
        model: ["7", "8", "9", "4", "5", "6", "1", "2", "3", ".", "0", "back"]
        Btn {
            required property var modelData
            width: keypad.keyWidth
            height: keypad.keyHeight
            size: 26
            text: modelData === "back" ? "\u232b" : modelData
            onTapped: keypad.app.key(modelData)
        }
    }
}
