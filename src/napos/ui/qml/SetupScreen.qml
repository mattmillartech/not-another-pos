import QtQuick

Item {
    id: setup
    property var v: app.view
    property var s: v.setup
    Header { title: v.shop + "  \u00b7  Setup" }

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
            onTapped: app.setupToggleConfirm()
        }
        Label {
            width: 556
            wrapMode: Text.WordWrap
            color: "#4a545e"
            text: "Press this once the key is on paper, then choose the admin passcode on the right."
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
        Keypad {
            anchors.horizontalCenter: parent.horizontalCenter
            bottomLeftKey: "back"
            bottomRightKey: "OK"
            bottomRightPrimary: true
            bottomRightEnabled: !!setup.s.canSubmit
            keyHandler: function(k) { k === "back" ? app.setupBack() : k === "OK" ? app.setupOk() : app.setupKey(k) }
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
