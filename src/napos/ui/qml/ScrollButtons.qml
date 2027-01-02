pragma ComponentBehavior: Bound
import QtQuick

// The centre stays free for the page's primary actions.
Item {
    id: controls
    required property Flickable viewport
    required property string subject
    property int buttonWidth: 112
    readonly property real maximumOffset: Math.max(0, viewport.contentHeight - viewport.height)
    readonly property real step: Math.max(1, viewport.height * 0.85)
    visible: viewport.visible && maximumOffset > 0

    function move(direction: int) {
        viewport.cancelFlick()
        viewport.contentY = Math.max(0, Math.min(maximumOffset, viewport.contentY + direction * step))
    }
    Btn {
        anchors.left: parent.left
        width: controls.buttonWidth
        height: parent.height
        size: Theme.fontMd
        text: controls.subject + " up"
        enabled: controls.viewport.contentY > 0
        onTapped: controls.move(-1)
    }
    Btn {
        anchors.right: parent.right
        width: controls.buttonWidth
        height: parent.height
        size: Theme.fontMd
        text: controls.subject + " down"
        enabled: controls.viewport.contentY < controls.maximumOffset
        onTapped: controls.move(1)
    }
}
