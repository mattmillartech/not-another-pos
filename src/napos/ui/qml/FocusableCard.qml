pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: card
    property string accessibleName: ""
    property string accessibleDescription: ""
    property int accessibleRole: Accessible.Button
    property bool checkable: false
    property bool checked: false
    property color baseColor: Theme.surface
    property color pressedColor: Theme.surfacePressed
    property color borderColor: Theme.border
    property color focusRingColor: Theme.focusRing
    property bool bordered: true
    readonly property bool down: card.enabled && area.pressed
    readonly property bool pressed: card.down
    default property alias content: contentItem.data
    signal tapped()
    signal pointerPressed()
    signal pointerTapped()
    signal keyTapped()

    radius: Theme.radiusMd
    color: card.down ? card.pressedColor : card.baseColor
    border.color: card.borderColor
    border.width: card.bordered ? 1 : 0

    activeFocusOnTab: card.enabled && card.visible
    Accessible.role: card.accessibleRole
    Accessible.name: card.accessibleName
    Accessible.description: card.accessibleDescription
    Accessible.checkable: card.checkable
    Accessible.checked: card.checked
    Accessible.focusable: card.enabled && card.visible
    Accessible.focused: card.activeFocus
    Accessible.pressed: card.down
    Accessible.ignored: !card.visible

    Keys.onReturnPressed: function(event) {
        if (!card.enabled) return
        event.accepted = true
        if (!event.isAutoRepeat) {
            card.keyTapped()
            card.tapped()
        }
    }
    Keys.onEnterPressed: function(event) {
        if (!card.enabled) return
        event.accepted = true
        if (!event.isAutoRepeat) {
            card.keyTapped()
            card.tapped()
        }
    }
    Keys.onSpacePressed: function(event) {
        if (!card.enabled) return
        event.accepted = true
        if (!event.isAutoRepeat) {
            card.keyTapped()
            card.tapped()
        }
    }

    MouseArea {
        id: area
        anchors.fill: parent
        onPressed: card.pointerPressed()
        onClicked: {
            card.pointerTapped()
            card.tapped()
        }
    }

    Item {
        id: contentItem
        anchors.fill: parent
    }

    Rectangle {
        objectName: "cardFocusRing"
        visible: card.activeFocus
        anchors.fill: parent
        anchors.margins: 1
        radius: Math.max(0, card.radius - 1)
        color: "transparent"
        border.width: 3
        border.color: card.focusRingColor
        z: 10
    }
}
