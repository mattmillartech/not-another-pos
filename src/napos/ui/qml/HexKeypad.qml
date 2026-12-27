import QtQuick

// Touch-friendly 4x4 hexadecimal keypad (0-9, A-F) with Clear and Backspace for 64-hex recovery keys.
Column {
    id: pad
    property bool keysEnabled: true
    signal tapped(string key)
    signal back()
    signal cleared()
    width: 392
    spacing: 8

    Grid {
        columns: 4
        spacing: 8
        Repeater {
            model: ["7", "8", "9", "A", "4", "5", "6", "B", "1", "2", "3", "C", "0", "D", "E", "F"]
            Btn {
                width: 92
                height: 64
                size: 24
                enabled: pad.keysEnabled
                text: modelData
                onTapped: pad.tapped(modelData)
            }
        }
    }

    Row {
        spacing: 8
        Btn {
            width: 192
            height: 64
            size: 18
            enabled: pad.keysEnabled
            text: "Clear"
            onTapped: pad.cleared()
        }
        Btn {
            width: 192
            height: 64
            size: 24
            enabled: pad.keysEnabled
            text: "\u232b"
            onTapped: pad.back()
        }
    }
}
