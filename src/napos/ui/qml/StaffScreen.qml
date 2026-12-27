import QtQuick

// Staff roster and passcodes: add, rename, switch clerks on or off, and manage passcodes.
Item {
    id: screen
    property var v: app.view
    property var s: v.staff || ({})
    property var one: s.one || ({})
    property bool picked: !!one.name
    Header { title: "ADMIN  \u00b7  Staff"; admin: true; bannerRight: 632 }
    Btn { x: 640; y: 4; width: 88; height: 48; text: "Admin"; onTapped: app.go("admin") }
    Btn { x: 736; y: 4; width: 104; height: 48; text: "Settings"; onTapped: app.go("settings") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }
    Label {
        x: 16; y: 68; width: 488
        wrapMode: Text.WordWrap
        color: "#4a545e"
        text: "Active clerks appear on the Start screen. Passcodes are optional for clerks."
    }
    Column {
        x: 8; y: 128; spacing: 8
        Repeater {
            model: screen.s.rows || []
            Rectangle {
                width: 500; height: 62; radius: 8
                color: modelData.on ? "#1f3b57" : "white"
                border.color: modelData.on ? color : "#8b949e"
                Label {
                    x: 12; y: 8; width: 476
                    font.pixelSize: 20; font.bold: true
                    elide: Text.ElideRight
                    color: modelData.on ? "white" : (modelData.active ? "#16202a" : "#4a545e")
                    text: modelData.name
                }
                Label {
                    x: 12; y: 36; width: 476
                    font.pixelSize: 16
                    elide: Text.ElideRight
                    color: modelData.on ? "white" : "#4a545e"
                    text: modelData.detail
                }
                MouseArea { anchors.fill: parent; onClicked: app.staffPick(modelData.name) }
            }
        }
    }
    Pager {
        x: 8; y: 696; buttonWidth: 160; labelWidth: 164; barHeight: 64
        page: screen.s.page || 0
        pages: screen.s.pages || 1
        onTurned: function(delta) { app.staffTurn(delta) }
    }

    Column {
        x: 532; y: 72; width: 480; spacing: 12
        visible: screen.picked
        Row {
            spacing: 8
            Label {
                width: 344; height: 48
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideRight
                font.pixelSize: 24; font.bold: true
                text: screen.one.name || ""
            }
            Btn { width: 128; height: 48; text: "Rename"; onTapped: app.staffRename() }
        }
        Label {
            width: 480
            font.pixelSize: 16
            color: "#4a545e"
            text: screen.one.admin
                ? "Admin account"
                : (screen.one.active ? "Active clerk — shown on the Start screen." : "Switched off — hidden from the Start screen.")
        }
        Label { text: "Passcode" }
        Row {
            spacing: 8
            Btn {
                width: 236; height: 60
                text: screen.one.set ? "Change passcode" : "Set passcode"
                onTapped: app.choosePasscode(screen.one.name)
            }
            Btn {
                width: 236; height: 60
                text: "Remove passcode"
                visible: !screen.one.admin
                enabled: !!screen.one.set
                onTapped: app.removePasscode(screen.one.name)
            }
        }
        Label {
            width: 480
            visible: !!screen.one.admin
            font.pixelSize: 16
            color: "#4a545e"
            text: "The admin account always keeps a passcode."
        }
        Btn {
            width: 480; height: 60
            enabled: !screen.one.toggleBlocked
            primary: !screen.one.active
            text: screen.one.active ? "Active. Tap to switch off" : "Switched off. Tap to switch on"
            onTapped: app.staffToggleActive()
        }
        Label {
            width: 480
            visible: !!screen.one.toggleBlocked
            font.pixelSize: 16
            font.bold: true
            wrapMode: Text.WordWrap
            color: "#a3261b"
            text: screen.one.toggleBlocked || ""
        }
        Label {
            width: 480
            font.pixelSize: 16
            wrapMode: Text.WordWrap
            color: "#4a545e"
            text: "Past sales, refunds, and reports keep the clerk name they were recorded with."
        }
    }
    Label { x: 532; y: 632; width: 480; height: 56; verticalAlignment: Text.AlignBottom; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    Btn { x: 532; y: 696; width: 480; height: 64; primary: true; text: "Add clerk"; onTapped: app.staffAdd() }
}
