import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var r: v.recovery

    Header { app: componentRoot.app; title: v.shop + "  \u00b7  Recovery"; bannerRight: 640 }
    Btn {
        x: 648; y: 4; width: 176; height: 48; size: 16
        primary: r.mode === "key"
        enabled: !r.busy
        text: "Recover key"
        onTapped: componentRoot.app.recoverySetMode("key")
    }
    Btn {
        x: 832; y: 4; width: 184; height: 48; size: 16
        primary: r.mode === "db"
        enabled: !r.busy
        text: "Restore backup"
        onTapped: componentRoot.app.recoverySetMode("db")
    }

    // MODE 1: Recreate missing till.key from 64-hex recovery key
    Item {
        visible: r.mode === "key"
        x: 0; y: 68; width: 1024; height: 692

        Column {
            x: 24
            y: 12
            width: 556
            spacing: 14

            Label { font.pixelSize: 26; font.bold: true; text: "Recover missing key file" }
            Label {
                width: 556
                wrapMode: Text.WordWrap
                color: "#374151"
                text: (r.reason || "") + "\nEnter the 64-character recovery key from setup to recreate till.key and reopen the till."
            }
            Rectangle {
                width: 556
                height: 168
                radius: 8
                color: "white"
                border.color: r.error ? "#a3261b" : "#1f3b57"
                border.width: 2
                Label {
                    anchors.fill: parent
                    anchors.margins: 16
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    font.features: ({ "tnum": 1 })
                    font.pixelSize: 24
                    font.bold: true
                    color: r.formatted ? "#16202a" : "#6b7280"
                    text: r.formatted || "Enter your 64-character recovery key"
                }
            }
            Label {
                font.pixelSize: 16
                color: "#374151"
                text: (r.length || 0) + " / 64 characters  \u00b7  Folder: " + (r.folder || "")
                width: 556
                elide: Text.ElideMiddle
            }
            Label {
                visible: !!(r.error || r.busy)
                width: 556
                wrapMode: Text.WordWrap
                font.bold: true
                color: r.error ? "#a3261b" : "#1f3b57"
                text: r.busy ? (r.busyText || "Recovering...") : (r.error || "")
            }
        }

        Column {
            x: 608
            y: 12
            width: 392
            spacing: 12

            HexKeypad {
                keysEnabled: !r.busy
                onTapped: function(key) { componentRoot.app.recoveryKey(key) }
                onBack: componentRoot.app.recoveryBack()
                onCleared: componentRoot.app.recoveryClear()
            }
            Btn {
                width: 392
                height: 64
                primary: true
                enabled: !!r.keyReady
                text: r.busy ? "Verifying key..." : "Recreate key and open till"
                onTapped: componentRoot.app.recoverySubmitKey()
            }
        }
    }

    // MODE 2: Restore missing or damaged till.db from verified encrypted backup
    Item {
        visible: r.mode === "db"
        x: 0; y: 68; width: 1024; height: 692

        FolderList {
            x: 8
            f: r.picker || ({})
            empty: "No .db backup files or folders here."
            onUp: componentRoot.app.recoveryUp()
            onRoot: function(path) { componentRoot.app.recoveryRoot(path) }
            onPicked: function(path) { componentRoot.app.recoveryPick(path) }
            onTurned: function(delta) { componentRoot.app.recoveryTurn(delta) }
        }

        Column {
            x: 620
            y: 0
            width: 392
            spacing: 16

            Label { font.pixelSize: 24; font.bold: true; text: "Restore database backup" }
            Label {
                width: 392
                wrapMode: Text.WordWrap
                color: "#374151"
                text: (r.reason || "") + "\nSelect an encrypted .db backup file to verify and restore."
            }
            Rectangle {
                width: 392
                height: 84
                radius: 8
                color: "white"
                border.color: r.candidate ? "#1f3b57" : "#8b949e"
                border.width: r.candidate ? 2 : 1
                Label {
                    anchors.fill: parent
                    anchors.margins: 12
                    wrapMode: Text.WordWrap
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: 16
                    font.bold: !!r.candidate
                    text: r.candidate ? ("Selected: " + r.candidate) : "No backup file selected."
                }
            }
            Btn {
                width: 392
                height: 64
                primary: true
                enabled: !!r.canRestoreDb
                text: r.busy ? "Verifying backup..." : "Restore backup and open till"
                onTapped: componentRoot.app.recoverySubmitDb()
            }
            Label {
                visible: !!(r.error || r.busy)
                width: 392
                wrapMode: Text.WordWrap
                font.bold: true
                color: r.error ? "#a3261b" : "#1f3b57"
                text: r.busy ? (r.busyText || "Verifying...") : (r.error || "")
            }
        }
    }
}
