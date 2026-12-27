import QtQuick

Item {
    required property var app
    id: setup
    property var v: setup.app.view
    property var s: v.setup
    Header { app: setup.app; title: setup.s.shopName ? setup.s.shopName + "  \u00b7  Setup" : "Setup" }

    Column {
        x: 32
        y: 80
        width: 556
        spacing: 16
        Label { font.pixelSize: 28; font.bold: true; text: "Write down your recovery key" }
        Label {
            width: 556
            wrapMode: Text.WordWrap
            color: "#4a545e"
            text: "It is shown only now, and nothing keeps a copy you can read. Keep it away from this computer. Without it, a lost key file means that the sales cannot be opened again."
        }
        Rectangle {
            width: 556
            height: 168
            radius: 8
            color: "white"
            border.color: "#1f3b57"
            border.width: 2
            Label {
                anchors.fill: parent
                anchors.margins: 16
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                font.features: ({ "tnum": 1 })
                font.pixelSize: 26
                font.bold: true
                text: setup.s.recoveryKey || ""
            }
        }
        Btn {
            width: 556
            height: 72
            size: 20
            selected: !!setup.s.confirmed
            text: setup.s.confirmed ? "\u2713 I have recorded the recovery key" : "I have recorded the recovery key"
            onTapped: setup.app.setupToggleConfirm()
        }
        Column {
            width: 556
            spacing: 10
            Label { font.pixelSize: 18; font.bold: true; text: "Shop name & cash rounding" }
            Rectangle {
                width: 556
                height: 56
                radius: 8
                color: setupShopArea.pressed ? "#d5dbe1" : "#ffffff"
                border.color: "#8b949e"
                Label { x: 16; width: 140; anchors.verticalCenter: parent.verticalCenter; color: "#4a545e"; text: "Shop name" }
                Label {
                    x: 164
                    width: 376
                    anchors.verticalCenter: parent.verticalCenter
                    horizontalAlignment: Text.AlignRight
                    elide: Text.ElideRight
                    font.bold: !!setup.s.shopName
                    color: setup.s.shopName ? "#16202a" : "#606060"
                    text: setup.s.shopName || "Tap to set"
                }
                MouseArea { id: setupShopArea; anchors.fill: parent; onClicked: setup.app.setupEditShopName() }
            }
            Row {
                spacing: 11
                Btn { width: 178; height: 52; selected: setup.s.cashStep === 1; text: "Off (1\u00a2)"; onTapped: setup.app.setupCashStep(1) }
                Btn { width: 178; height: 52; selected: setup.s.cashStep === 5; text: "5\u00a2"; onTapped: setup.app.setupCashStep(5) }
                Btn { width: 178; height: 52; selected: setup.s.cashStep === 10; text: "10\u00a2"; onTapped: setup.app.setupCashStep(10) }
            }
            Label {
                width: 556
                wrapMode: Text.WordWrap
                font.pixelSize: 14
                color: "#4a545e"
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
            font.pixelSize: 24
            font.bold: true
            wrapMode: Text.WordWrap
            text: setup.s.prompt || "Choose an admin passcode"
        }
        Label {
            width: 360
            height: 44
            horizontalAlignment: Text.AlignHCenter
            font.pixelSize: 32
            text: setup.s.dots || ""
        }
        Keypad { app: setup.app;
            anchors.horizontalCenter: parent.horizontalCenter
            bottomLeftKey: "back"
            bottomRightKey: "OK"
            bottomRightPrimary: true
            bottomRightEnabled: !!setup.s.canSubmit
            keyHandler: function(k) { k === "back" ? setup.app.setupBack() : k === "OK" ? setup.app.setupOk() : setup.app.setupKey(k) }
        }
        Label {
            width: 360
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            color: "#a3261b"
            font.bold: true
            text: setup.s.message || ""
        }
    }
}
