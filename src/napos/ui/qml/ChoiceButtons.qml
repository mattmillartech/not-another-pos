pragma ComponentBehavior: Bound
import QtQuick

// A page of large buttons to choose from: three across and seven down.
Grid {
    id: choices
    property var model: []
    signal picked(string value)
    columns: 3
    spacing: 8
    Repeater {
        model: choices.model
        Btn {
            required property var modelData
            width: 330
            height: 64
            selected: modelData.on
            text: modelData.label
            note: modelData.note || ""
            onTapped: choices.picked(modelData.value)
        }
    }
}
