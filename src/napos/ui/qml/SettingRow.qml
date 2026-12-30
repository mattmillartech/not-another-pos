pragma ComponentBehavior: Bound
import QtQuick

// Clickable label-and-value setting card used on shop and setup screens.
Rectangle {
    id: row
    property string label: ""
    property string value: ""
    property string placeholder: "Not set"
    property int labelWidth: 170
    property int padX: 18
    property bool boldWhenSet: false
    signal clicked()

    width: 556
    height: 60
    radius: Theme.radiusLg
    color: !row.enabled ? Theme.surfaceDisabled : area.pressed ? Theme.surfacePressed : Theme.surface
    border.color: !row.enabled ? Theme.disabledBorder : Theme.border

    Label {
        x: row.padX
        width: row.labelWidth
        anchors.verticalCenter: parent.verticalCenter
        color: !row.enabled ? Theme.textDisabled : Theme.textMuted
        text: row.label
    }

    Label {
        x: row.padX + row.labelWidth + 8
        width: Math.max(0, row.width - (row.padX * 2) - row.labelWidth - 8)
        anchors.verticalCenter: parent.verticalCenter
        horizontalAlignment: Text.AlignRight
        elide: Text.ElideRight
        font.bold: row.boldWhenSet && !!row.value
        color: !row.enabled ? Theme.textDisabled : row.value ? Theme.textPrimary : Theme.textDisabled
        text: row.value || row.placeholder
    }

    MouseArea {
        id: area
        anchors.fill: parent
        enabled: row.enabled
        onClicked: row.clicked()
    }
}
