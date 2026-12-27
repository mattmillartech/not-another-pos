import QtQuick

Grid {
    columns: 3
    spacing: 8
    property int keyWidth: 104
    property int keyHeight: 72
    Repeater {
        model: ["7", "8", "9", "4", "5", "6", "1", "2", "3", ".", "0", "back"]
        Btn {
            width: parent.keyWidth
            height: parent.keyHeight
            size: 26
            text: modelData === "back" ? "\u232b" : modelData
            onTapped: app.key(modelData)
        }
    }
}
