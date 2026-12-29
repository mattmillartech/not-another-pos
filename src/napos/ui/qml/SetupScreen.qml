pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    id: setup
    property var v: setup.app.view
    property var s: v.setup
    Header { app: setup.app; title: setup.s.shopName ? setup.s.shopName + "  \u00b7  Setup" : "Setup" }

    Column {
        x: 32
        y: 72
        width: 556
        spacing: 10
        Label { font.pixelSize: Theme.fontH2; font.bold: true; text: "Write down your recovery key" }
        Label {
            width: 556
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontSm
            color: Theme.textMuted
            text: "It is shown only now, and nothing keeps a copy you can read. Keep it away from this computer. Without it, a lost key file means that the sales cannot be opened again."
        }
        Rectangle {
            width: 556
            height: 172
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.selected
            border.width: 2
            Label {
                anchors.fill: parent
                anchors.margins: 12
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideNone
                font.features: ({ "tnum": 1 })
                font.pixelSize: Theme.fontHeading
                font.bold: true
                text: setup.s.recoveryKey || ""
            }
        }
        Btn {
            objectName: "setupConfirmBtn"
            width: 556
            height: 60
            size: 20
            selected: !!setup.s.confirmed
            text: setup.s.confirmed ? "\u2713 I have recorded the recovery key" : "I have recorded the recovery key"
            onTapped: setup.app.setupToggleConfirm()
        }
        Column {
            width: 556
            spacing: 8
            Label { font.pixelSize: Theme.fontBody; font.bold: true; text: "Shop name, currency & cash rounding" }
            Rectangle {
                width: 556
                height: 50
                radius: Theme.radiusMd
                color: setupShopArea.pressed ? Theme.surfacePressed : Theme.surface
                border.color: Theme.border
                Label { x: 16; width: 140; anchors.verticalCenter: parent.verticalCenter; color: Theme.textMuted; text: "Shop name" }
                Label {
                    x: 164
                    width: 376
                    anchors.verticalCenter: parent.verticalCenter
                    horizontalAlignment: Text.AlignRight
                    elide: Text.ElideRight
                    font.bold: !!setup.s.shopName
                    color: setup.s.shopName ? Theme.textPrimary : Theme.textDisabled
                    text: setup.s.shopName || "Tap to set"
                }
                MouseArea { id: setupShopArea; anchors.fill: parent; onClicked: setup.app.setupEditShopName() }
            }
            Rectangle {
                objectName: "setupCurrencyRow"
                width: 556
                height: 50
                radius: Theme.radiusMd
                color: setupCurrencyArea.pressed ? Theme.surfacePressed : Theme.surface
                border.color: Theme.border
                Label { x: 16; width: 140; anchors.verticalCenter: parent.verticalCenter; color: Theme.textMuted; text: "Currency" }
                Label {
                    x: 164
                    width: 376
                    anchors.verticalCenter: parent.verticalCenter
                    horizontalAlignment: Text.AlignRight
                    elide: Text.ElideRight
                    font.bold: true
                    color: Theme.textPrimary
                    text: setup.s.currencySummary || ""
                }
                MouseArea { id: setupCurrencyArea; anchors.fill: parent; onClicked: setup.app.openCurrencyPicker() }
            }
            Row {
                spacing: 11
                Repeater {
                    model: setup.s.cashSteps || []
                    Btn {
                        required property var modelData
                        width: 178
                        height: 50
                        selected: setup.s.cashStep === modelData.step
                        text: modelData.label
                        onTapped: setup.app.setupCashStep(modelData.step)
                    }
                }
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
        Label {
            width: 360
            height: 44
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: Theme.fontH1
            text: setup.s.dots || ""
        }
        Keypad { app: setup.app;
            anchors.horizontalCenter: parent.horizontalCenter
            bottomLeftKey: "back"
            bottomRightKey: "OK"
            bottomRightPrimary: true
            bottomRightEnabled: !!setup.s.canSubmit
            keyHandler: function(k) { k === "back" ? setup.app.setupBack() : k === "OK" ? setup.app.setupOk() : setup.app.setupTap(k) }
        }
        Label {
            width: 360
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            color: Theme.danger
            font.bold: true
            text: setup.s.message || ""
        }
    }

    CurrencyPicker {
        app: setup.app
        visible: !!(setup.s.currencyPicker && setup.s.currencyPicker.open)
        p: setup.s.currencyPicker || ({})
    }
}
