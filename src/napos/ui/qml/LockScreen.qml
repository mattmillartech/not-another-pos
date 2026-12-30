pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: componentRoot
    required property Controller app
    property var l: componentRoot.app.view.lock
    color: Theme.canvasBg
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched
    Header { app: componentRoot.app; title: "Locked" }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 80
        spacing: 12
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; font.pixelSize: Theme.fontH2; wrapMode: Text.WordWrap; text: componentRoot.l.title || "" }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: Theme.textSubtle; text: componentRoot.l.hint || "" }
        Item {
            width: 328
            height: 48
            Row {
                objectName: "passcodeSlots"
                anchors.centerIn: parent
                spacing: 8
                Repeater {
                    model: Math.min(8, Math.max(4, componentRoot.l.digitCount || 0))
                    Rectangle {
                        id: delegateItem
                        required property int index
                        objectName: "passcodeSlot"
                        property bool filled: index < (componentRoot.l.digitCount || 0)
                        width: 34
                        height: 44
                        radius: Theme.radiusMd
                        color: Theme.surface
                        border.color: filled ? Theme.selected : Theme.border
                        border.width: filled ? 2 : 1
                        Rectangle {
                            objectName: "passcodeSlotDot"
                            anchors.centerIn: parent
                            width: 12
                            height: 12
                            radius: Theme.radiusMd
                            color: Theme.textPrimary
                            visible: parent.filled
                        }
                    }
                }
            }
        }
        Keypad { app: componentRoot.app;
            bottomLeftKey: "back"
            bottomRightKey: "OK"
            bottomRightPrimary: true
            bottomRightEnabled: !!componentRoot.l.canSubmit
            keyHandler: function(k) { k === "back" ? componentRoot.app.lockBack() : k === "OK" ? componentRoot.app.lockOk() : componentRoot.app.lockTap(k) }
        }
        Row {
            width: 328
            spacing: 8
            Btn {
                width: componentRoot.l.escalate ? 120 : 328
                height: 64
                text: componentRoot.l.cancel || "Cancel"
                onTapped: componentRoot.app.lockCancel()
            }
            Btn {
                visible: !!componentRoot.l.escalate
                enabled: !!componentRoot.l.canEscalate
                width: 200
                height: 64
                text: componentRoot.l.escalate || ""
                onTapped: componentRoot.app.lockEscalate()
            }
        }
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; color: Theme.danger; font.bold: true; wrapMode: Text.WordWrap; text: componentRoot.l.message || componentRoot.app.view.message }
    }
}
