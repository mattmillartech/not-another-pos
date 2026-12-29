import QtQuick

// Share touch, keyboard and assistive-technology activation without auto-repeat.
MouseArea {
    id: control
    required property string actionName
    property string description: ""
    signal activated()
    signal keyboardPressed()
    readonly property bool behindDialog: {
        for (let item = parent; item; item = item.parent) {
            if (item instanceof ModalOverlay) return false
            if ("modalOpen" in item) return item.modalOpen // qmllint disable missing-property
        }
        return false
    }
    activeFocusOnTab: enabled && visible && !behindDialog
    Accessible.role: Accessible.Button
    Accessible.name: actionName
    Accessible.description: description
    Accessible.focusable: !behindDialog
    Accessible.onPressAction: activate()
    function activate() {
        if (enabled && visible && !behindDialog) { keyboardPressed(); activated() }
    }
    onClicked: activated()
    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_Space || event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
            event.accepted = true
            if (!event.isAutoRepeat) activate()
        }
    }
    Rectangle {
        anchors.fill: parent
        visible: control.activeFocus
        radius: Theme.radiusMd
        color: "transparent"
        border.width: 3
        border.color: Theme.textPrimary
        Rectangle {
            anchors.fill: parent
            anchors.margins: parent.border.width
            radius: Theme.radiusSm
            color: "transparent"
            border.width: 2
            border.color: Theme.textOnDark
        }
    }
}
