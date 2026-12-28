import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var b: v.backup

    Header {
        app: componentRoot.app
        title: "ADMIN  \u00b7  Backup & restore"
        admin: true
        adminNav: true
        navEnabled: !b.busy
        actions: [
            Btn { width: 96; height: 48; text: "Settings"; enabled: !b.busy; onTapped: componentRoot.app.go("settings") }
        ]
    }

    // MAIN VIEW: Encrypted backups (left) + Restore and recovery (right)
    Item {
        visible: (b.mode || "main") === "main"
        x: 0; y: 56; width: 1024; height: 712

        Column {
            x: 16
            y: 20
            width: 560
            spacing: 16

            Label { font.pixelSize: 18; color: "#16202a"; text: "Encrypted backups" }

            Rectangle {
                width: 560
                height: 92
                radius: 8
                color: "white"
                border.color: "#8b949e"
                Column {
                    anchors.fill: parent
                    anchors.margins: 16
                    spacing: 10
                    Label {
                        width: 528
                        font.pixelSize: 16
                        font.bold: !!b.lastBackupGood
                        color: b.lastBackupGood ? "#14633f" : "#16202a"
                        elide: Text.ElideRight
                        text: "Last verified backup: " + (b.lastBackup || "Never")
                    }
                    Label {
                        width: 528
                        font.pixelSize: 16
                        color: "#16202a"
                        elide: Text.ElideMiddle
                        text: "Destination: " + (b.folder || "Not chosen")
                    }
                }
            }

            Row {
                spacing: 12
                Btn {
                    width: 274
                    height: 56
                    size: 16
                    enabled: !!b.saves && !b.busy
                    text: "Choose folder"
                    onTapped: componentRoot.app.backupOpenFolder()
                }
                Btn {
                    width: 274
                    height: 56
                    size: 16
                    selected: !!b.saves
                    enabled: !!b.saves && !b.busy
                    text: b.intervalText || "Reminder: every 24 hours"
                    onTapped: componentRoot.app.backupCycleInterval()
                }
            }

            Btn {
                width: 560
                height: 64
                size: 18
                primary: true
                enabled: !!b.canBackup
                text: b.busy ? (b.busyText || "Backing up...") : "Back up now"
                onTapped: componentRoot.app.backupRunNow()
            }

            Label {
                width: 560
                font.pixelSize: 15
                color: "#374151"
                wrapMode: Text.WordWrap
                text: b.saves
                    ? "Saves a verified encrypted copy of sales and stock. Never copies the key file."
                    : "Demo mode keeps all data in memory. Disk backups and restore are disabled."
            }
        }

        Column {
            x: 612
            y: 20
            width: 396
            spacing: 16

            Label { font.pixelSize: 18; color: "#16202a"; text: "Restore and recovery" }

            Rectangle {
                width: 396
                height: 92
                radius: 8
                color: "white"
                border.color: "#8b949e"
                Label {
                    anchors.fill: parent
                    anchors.margins: 16
                    font.pixelSize: 15
                    color: "#16202a"
                    wrapMode: Text.WordWrap
                    verticalAlignment: Text.AlignVCenter
                    text: "Restoring replaces the current ledger with a verified backup after checking integrity and admin passcode."
                }
            }

            Btn {
                width: 396
                height: 56
                size: 16
                enabled: !!b.canRestore
                text: "Restore from backup..."
                onTapped: componentRoot.app.backupOpenRestore()
            }

            Label {
                visible: !!b.restoreBlocked && !!b.saves
                width: 396
                font.pixelSize: 15
                font.bold: true
                color: "#a3261b"
                wrapMode: Text.WordWrap
                text: b.restoreBlocked || ""
            }

            Btn {
                width: 396
                height: 56
                size: 16
                enabled: !!b.canVerify
                text: "Verify recovery key"
                onTapped: componentRoot.app.backupOpenVerify()
            }

            Label {
                width: 396
                font.pixelSize: 15
                color: "#374151"
                wrapMode: Text.WordWrap
                text: "If the key file is missing at startup, the till opens the Recovery screen automatically."
            }
        }

        Label {
            x: 16
            y: 620
            width: 992
            wrapMode: Text.WordWrap
            font.bold: true
            color: (b.error || v.message) ? "#a3261b" : "#14633f"
            text: b.busy ? (b.busyText || "") : (b.error || v.message || b.notice || "")
        }
    }

    // SUB-VIEW: Choose backup destination folder
    Item {
        visible: b.mode === "folder"
        x: 0; y: 68; width: 1024; height: 692

        FolderList {
            x: 8
            f: b.folderPicker || ({})
            empty: "No subfolders here. Tap Use this folder to save backups here."
            onUp: componentRoot.app.backupFolderUp()
            onRoot: function(path) { componentRoot.app.backupFolderRoot(path) }
            onPicked: function(path) { componentRoot.app.backupFolderPick(path) }
            onTurned: function(delta) { componentRoot.app.backupFolderTurn(delta) }
        }

        Column {
            x: 620
            y: 0
            width: 392
            spacing: 16

            Label { font.pixelSize: 20; font.bold: true; text: "Choose backup folder" }
            Label {
                width: 392
                wrapMode: Text.WordWrap
                color: "#374151"
                text: "Pick a removable USB drive or local folder to store encrypted database backups."
            }
            Btn {
                width: 392
                height: 64
                primary: true
                enabled: !b.busy
                text: "Use this folder"
                onTapped: componentRoot.app.backupChooseFolder()
            }
            Btn {
                width: 392
                height: 64
                enabled: !b.busy
                text: "Back"
                onTapped: componentRoot.app.backupBack()
            }
            Label {
                width: 392
                wrapMode: Text.WordWrap
                font.bold: true
                color: "#a3261b"
                text: b.error || ""
            }
        }
    }

    // SUB-VIEW: Restore from backup file
    Item {
        visible: b.mode === "restore"
        x: 0; y: 68; width: 1024; height: 692

        FolderList {
            x: 8
            f: b.restorePicker || ({})
            empty: "No .db backup files or folders here."
            onUp: componentRoot.app.backupRestoreUp()
            onRoot: function(path) { componentRoot.app.backupRestoreRoot(path) }
            onPicked: function(path) { componentRoot.app.backupRestorePick(path) }
            onTurned: function(delta) { componentRoot.app.backupRestoreTurn(delta) }
        }

        Column {
            x: 620
            y: 0
            width: 392
            spacing: 16

            Label { font.pixelSize: 20; font.bold: true; text: "Restore from backup" }
            Label {
                width: 392
                wrapMode: Text.WordWrap
                color: "#374151"
                text: "Tap an encrypted .db backup file to verify integrity, foreign keys, and schema version before restoring."
            }
            Rectangle {
                width: 392
                height: 96
                radius: 8
                color: "white"
                border.color: b.restoreInfo ? "#14633f" : b.error ? "#a3261b" : "#8b949e"
                border.width: (b.restoreInfo || b.error) ? 2 : 1
                Label {
                    anchors.fill: parent
                    anchors.margins: 12
                    wrapMode: Text.WordWrap
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: 15
                    font.bold: !!(b.restoreInfo || b.error)
                    color: b.restoreInfo ? "#14633f" : b.error ? "#a3261b" : "#374151"
                    text: b.busy ? (b.busyText || "Verifying...") : (b.restoreInfo || b.error || "No backup file selected.")
                }
            }
            Btn {
                width: 392
                height: 64
                primary: true
                enabled: !!b.canConfirmRestore
                text: "Restore this backup"
                onTapped: componentRoot.app.backupConfirmRestore()
            }
            Btn {
                width: 392
                height: 64
                enabled: !b.busy
                text: "Back"
                onTapped: componentRoot.app.backupBack()
            }
        }
    }

    // SUB-VIEW: Verify recovery key
    Item {
        visible: b.mode === "verify"
        x: 0; y: 68; width: 1024; height: 692

        Column {
            x: 16
            y: 8
            width: 560
            spacing: 16

            Label { font.pixelSize: 22; font.bold: true; text: "Verify recovery key" }
            Label {
                width: 560
                wrapMode: Text.WordWrap
                color: "#374151"
                text: "Enter the 64-character recovery key from your paper copy to confirm it matches this till's active key. The stored key is never shown."
            }
            Rectangle {
                width: 560
                height: 168
                radius: 8
                color: "white"
                border.color: b.verifyResult ? (b.verifyMatch ? "#14633f" : "#a3261b") : "#1f3b57"
                border.width: 2
                Label {
                    anchors.fill: parent
                    anchors.margins: 16
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    font.features: ({ "tnum": 1 })
                    font.pixelSize: 24
                    font.bold: true
                    color: b.verifyFormatted ? "#16202a" : "#6b7280"
                    text: b.verifyFormatted || "Tap keys on the right to enter 64 hex characters"
                }
            }
            Label {
                font.pixelSize: 16
                color: "#374151"
                text: (b.verifyLength || 0) + " / 64 characters"
            }
            Label {
                visible: !!b.verifyResult
                width: 560
                wrapMode: Text.WordWrap
                font.pixelSize: 18
                font.bold: true
                color: b.verifyMatch ? "#14633f" : "#a3261b"
                text: b.verifyResult || ""
            }
            Btn {
                width: 200
                height: 64
                text: "Back"
                onTapped: componentRoot.app.backupBack()
            }
        }

        Column {
            x: 612
            y: 8
            width: 392
            spacing: 12

            HexKeypad {
                keysEnabled: !b.busy
                onTapped: function(key) { componentRoot.app.backupVerifyKey(key) }
                onBack: componentRoot.app.backupVerifyBack()
                onCleared: componentRoot.app.backupVerifyClear()
            }
            Btn {
                width: 392
                height: 64
                primary: true
                enabled: !!b.verifyReady
                text: "Verify key"
                onTapped: componentRoot.app.backupVerifyCheck()
            }
        }
    }
}
