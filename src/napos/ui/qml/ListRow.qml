pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: row
    property bool selected: false
    property color baseColor: Theme.surface
    property bool bordered: true
    readonly property alias pressed: area.pressed
    default property alias content: contentItem.data
    signal tapped()

    radius: Theme.radiusMd
    color: selected ? (area.pressed ? Theme.surfaceSelectedPressed : Theme.surfaceSelected) : (area.pressed ? Theme.surfacePressed : baseColor)
    border.color: selected ? Theme.selected : Theme.border
    border.width: bordered ? 1 : 0

    MouseArea {
        id: area
        anchors.fill: parent
        onClicked: row.tapped()
    }

    Rectangle {
        objectName: "selectedBar"
        visible: row.selected
        width: 4
        height: parent.height
        topLeftRadius: row.radius
        bottomLeftRadius: row.radius
        color: Theme.selected
    }

    Item {
        id: contentItem
        anchors.fill: parent
    }
}
