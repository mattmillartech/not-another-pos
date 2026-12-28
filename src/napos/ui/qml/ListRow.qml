import QtQuick

Rectangle {
    id: row
    property bool selected: false
    property color baseColor: "white"
    property bool bordered: true
    readonly property alias pressed: area.pressed
    default property alias content: contentItem.data
    signal tapped()

    radius: 8
    color: selected ? (area.pressed ? "#c5d6e6" : "#dce6ef") : (area.pressed ? "#d5dbe1" : baseColor)
    border.color: selected ? "#1f3b57" : "#8b949e"
    border.width: bordered ? 1 : 0

    MouseArea {
        id: area
        anchors.fill: parent
        onClicked: row.tapped()
    }

    Item {
        id: contentItem
        anchors.fill: parent
    }
}
