pragma ComponentBehavior: Bound
import QtQuick

// Clickable label-and-value setting card used on shop and setup screens.
FocusableCard {
    id: row
    property string label: ""
    property string hint: ""
    property string value: ""
    property string placeholder: "Not set"
    property int labelWidth: 170
    property int padX: 18
    property bool boldWhenSet: false
    signal clicked()

    width: 556
    height: 60
    radius: Theme.radiusLg
    baseColor: !row.enabled ? Theme.surfaceDisabled : Theme.surface
    borderColor: !row.enabled ? Theme.disabledBorder : Theme.border
    accessibleName: row.label + (row.hint ? ", " + row.hint : "") + ", " + (row.value || row.placeholder)
    onTapped: row.clicked()

    Column {
        x: row.padX
        width: row.labelWidth
        anchors.verticalCenter: parent.verticalCenter
        spacing: 2
        Label {
            width: parent.width
            color: !row.enabled ? Theme.textDisabled : Theme.textMuted
            font.bold: row.hint !== ""
            text: row.label
        }
        Label {
            visible: row.hint !== ""
            width: parent.width
            font.pixelSize: Theme.fontXs
            color: !row.enabled ? Theme.textDisabled : Theme.textSubtle
            text: row.hint
        }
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
}
