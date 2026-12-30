pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: setup
    property var s: setup.app.setup.view
    Header { app: setup.app; title: setup.s.shopName ? setup.s.shopName + "  \u00b7  Setup" : "Setup" }

    Column {
        x: 32
        y: 80
        width: 556
        spacing: 16
        Label { font.pixelSize: Theme.fontH2; font.bold: true; text: "Write down your recovery key" }
        Label {
            width: 556
            wrapMode: Text.WordWrap
            color: Theme.textMuted
            text: "It is shown only now, and nothing keeps a copy you can read. Keep it away from this computer. Without it, a lost key file means that the sales cannot be opened again."
        }
        Rectangle {
            width: 556
            height: 168
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.selected
            border.width: 2
            Label {
                anchors.fill: parent
                anchors.margins: 16
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                font.features: ({ "tnum": 1 })
                font.pixelSize: Theme.fontHeading
                font.bold: true
                text: setup.s.recoveryKey || ""
            }
        }
        Btn {
            width: 556
            height: 72
            size: 20
            selected: !!setup.s.confirmed
            enabled: !setup.s.busy
            text: setup.s.confirmed ? "\u2713 I have recorded the recovery key" : "I have recorded the recovery key"
            onTapped: setup.app.setup.setupToggleConfirm()
        }
        Column {
            width: 556
            spacing: 10
            Label { font.pixelSize: Theme.fontBody; font.bold: true; text: "Shop name & cash rounding" }
            Rectangle {
                objectName: "setupShopNameTile"
                width: 556
                height: 56
                radius: Theme.radiusMd
                color: setup.s.busy ? Theme.surfaceDisabled : setupShopArea.pressed ? Theme.surfacePressed : Theme.surface
                border.color: setup.s.busy ? Theme.disabledBorder : Theme.border
                Label { x: 16; width: 140; anchors.verticalCenter: parent.verticalCenter; color: setup.s.busy ? Theme.textDisabled : Theme.textMuted; text: "Shop name" }
                Label {
                    x: 164
                    width: 376
                    anchors.verticalCenter: parent.verticalCenter
                    horizontalAlignment: Text.AlignRight
                    elide: Text.ElideRight
                    font.bold: !!setup.s.shopName
                    color: setup.s.busy ? Theme.textDisabled : setup.s.shopName ? Theme.textPrimary : Theme.textDisabled
                    text: setup.s.shopName || "Tap to set"
                }
                MouseArea { id: setupShopArea; anchors.fill: parent; enabled: !setup.s.busy; onClicked: setup.app.setup.setupEditShopName() }
            }
            Row {
                spacing: 11
                Btn { width: 178; height: 52; selected: setup.s.cashStep === 1; enabled: !setup.s.busy; text: "Off (1\u00a2)"; onTapped: setup.app.setup.setupCashStep(1) }
                Btn { width: 178; height: 52; selected: setup.s.cashStep === 5; enabled: !setup.s.busy; text: "5\u00a2"; onTapped: setup.app.setup.setupCashStep(5) }
                Btn { width: 178; height: 52; selected: setup.s.cashStep === 10; enabled: !setup.s.busy; text: "10\u00a2"; onTapped: setup.app.setup.setupCashStep(10) }
            }
            Label {
                width: 556
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSm
                color: Theme.textMuted
                text: "Confirm the recovery key, set your shop details if you wish, then choose the admin passcode on the right."
            }
        }
    }

    Column {
        x: 628
        y: 80
        width: 360
        spacing: 12
        Label {
            width: 360
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: Theme.fontHeading
            font.bold: true
            wrapMode: Text.WordWrap
            text: setup.s.prompt || "Choose an admin passcode"
        }
        Item {
            width: 360
            height: 48
            Row {
                objectName: "passcodeSlots"
                anchors.centerIn: parent
                spacing: 8
                Repeater {
                    model: Math.min(8, Math.max(4, setup.s.digitCount || 0))
                    Rectangle {
                        id: delegateItem
                        required property int index
                        objectName: "passcodeSlot"
                        property bool filled: index < (setup.s.digitCount || 0)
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
            objectName: "setupBusyLabel"
            width: 360
            visible: !!setup.s.busy
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: Theme.fontSm
            font.bold: true
            color: Theme.textSubtle
            text: "Saving..."
        }
        Keypad { app: setup.app;
            anchors.horizontalCenter: parent.horizontalCenter
            bottomLeftKey: "back"
            bottomRightKey: "OK"
            bottomRightPrimary: true
            keysEnabled: !setup.s.busy
            bottomRightEnabled: !!setup.s.canSubmit
            keyHandler: function(k) { k === "back" ? setup.app.setup.setupBack() : k === "OK" ? setup.app.setup.setupOk() : setup.app.setup.setupTap(k) }
        }
        Btn {
            anchors.horizontalCenter: parent.horizontalCenter
            width: 328
            height: 56
            visible: !!setup.s.confirming
            enabled: !setup.s.busy
            text: "Start over"
            onTapped: setup.app.setup.setupRestart()
        }
        Label {
            width: 360
            visible: text !== ""
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            color: Theme.danger
            font.bold: true
            text: setup.s.message || ""
        }
    }
}
