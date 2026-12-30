pragma ComponentBehavior: Bound
import QtQuick

FocusableCard {
    id: row
    property bool selected: false

    baseColor: Theme.surface
    pressedColor: row.selected ? Theme.surfaceSelectedPressed : Theme.surfacePressed
    color: row.selected ? (row.down ? Theme.surfaceSelectedPressed : Theme.surfaceSelected) : (row.down ? Theme.surfacePressed : row.baseColor)
    borderColor: row.selected ? Theme.selected : Theme.border
    checked: row.selected

    Rectangle {
        objectName: "selectedBar"
        visible: row.selected
        width: 4
        height: parent.height
        topLeftRadius: row.radius
        bottomLeftRadius: row.radius
        color: Theme.selected
    }
}
