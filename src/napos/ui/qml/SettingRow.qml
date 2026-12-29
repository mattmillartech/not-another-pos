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
    border.color: row.enabled ? Theme.border : Theme.disabledBorder

    Label {
        x: row.padX
        width: row.labelWidth
        anchors.verticalCenter: parent.verticalCenter
        color: row.enabled ? Theme.textMuted : Theme.textDisabled
        text: row.label
    }

    Label {
        x: row.padX + row.labelWidth + 8
        width: Math.max(0, row.width - (row.padX * 2) - row.labelWidth - 8)
        anchors.verticalCenter: parent.verticalCenter
        horizontalAlignment: Text.AlignRight
        elide: Text.ElideRight
        font.bold: row.boldWhenSet && !!row.value
        color: row.enabled && row.value ? Theme.textPrimary : Theme.textDisabled
        text: row.value || row.placeholder
    }

    ActionArea {
        actionName: row.label + " " + (row.value || row.placeholder)
        id: area
        anchors.fill: parent
        onActivated: row.clicked()
    }
}
