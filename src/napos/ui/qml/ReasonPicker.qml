pragma ComponentBehavior: Bound
import QtQuick

// Preset reason buttons plus a custom-reason button that highlights when a non-preset reason is entered.
Column {
    id: picker
    property var reasons: []
    property string reason: ""
    property int buttonWidth: 392
    property int buttonHeight: 56
    property int buttonSize: Theme.fontBody
    property string customObjectName: ""
    readonly property var reasonList: reasons || []
    readonly property bool customSelected: !!reason && reasonList.indexOf(reason) < 0
    signal reasonPicked(string value)
    signal customTapped()
    spacing: 8

    Repeater {
        model: picker.reasonList
        Btn {
            required property string modelData
            width: picker.buttonWidth
            height: picker.buttonHeight
            size: picker.buttonSize
            selected: picker.reason === modelData
            text: modelData
            onTapped: picker.reasonPicked(modelData)
        }
    }
    Btn {
        objectName: picker.customObjectName
        width: picker.buttonWidth
        height: picker.buttonHeight
        size: picker.buttonSize
        selected: picker.customSelected
        text: picker.customSelected ? picker.reason : "Type another reason"
        onTapped: picker.customTapped()
    }
}
