pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: componentRoot
    required property Controller app
    property var l: componentRoot.app.view.lock
    readonly property bool lockedOut: !l.busy && (l.lockoutSeconds || 0) > 0
    readonly property string rawMessage: l.message || componentRoot.app.view.message || ""
    readonly property bool messageIsWait: rawMessage.indexOf("Wait ") >= 0
    readonly property string lockoutText: messageIsWait ? rawMessage : "Too many wrong tries. Wait " + (l.lockoutSeconds || 0) + " seconds."
    color: Theme.canvasBg
    MouseArea { anchors.fill: parent }  // nothing underneath can be touched
    Header { app: componentRoot.app; title: "Locked" }
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 68
        spacing: 12
        Label { width: 328; horizontalAlignment: Text.AlignHCenter; font.pixelSize: Theme.fontH2; wrapMode: Text.WordWrap; text: componentRoot.l.title || "" }
        Label { width: 328; visible: text !== ""; horizontalAlignment: Text.AlignHCenter; color: Theme.textSubtle; text: componentRoot.l.hint || "" }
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
        Label {
            objectName: "lockBusyLabel"
            width: 328
            visible: !!componentRoot.l.busy
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: Theme.fontSm
            font.bold: true
            color: Theme.textSubtle
            text: componentRoot.l.busyText || ""
        }
        Rectangle {
            objectName: "lockoutBanner"
            width: 328
            height: lockoutLabel.implicitHeight + 16
            visible: componentRoot.lockedOut
            radius: Theme.radiusMd
            color: Theme.dangerSurface
            border.color: Theme.dangerBorder
            border.width: 1
            Label {
                id: lockoutLabel
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: 12
                anchors.rightMargin: 12
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSm
                font.bold: true
                color: Theme.danger
                text: componentRoot.lockoutText
            }
        }
        Keypad { app: componentRoot.app;
            bottomLeftKey: "back"
            bottomRightKey: "OK"
            bottomRightPrimary: true
            keysEnabled: !componentRoot.l.busy && !componentRoot.lockedOut
            bottomRightEnabled: !!componentRoot.l.canSubmit
            keyHandler: function(k) { k === "back" ? componentRoot.app.lockBack() : k === "OK" ? componentRoot.app.lockOk() : componentRoot.app.lockTap(k) }
        }
        Row {
            width: 328
            spacing: componentRoot.l.confirming ? 12 : 8
            Btn {
                width: 158
                height: 64
                visible: !!componentRoot.l.confirming
                enabled: !componentRoot.l.busy
                text: "Start over"
                onTapped: componentRoot.app.lockRestart()
            }
            Btn {
                width: componentRoot.l.confirming ? 158 : (componentRoot.l.escalate ? 120 : 328)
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
        Label {
            width: 328
            visible: text !== ""
            horizontalAlignment: Text.AlignHCenter
            color: Theme.danger
            font.bold: true
            wrapMode: Text.WordWrap
            text: (componentRoot.lockedOut && componentRoot.messageIsWait) ? "" : componentRoot.rawMessage
        }
    }
}
