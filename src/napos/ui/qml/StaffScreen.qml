import QtQuick

// Cashiers who can sign in on the till: add, rename, passcodes, and soft deactivation.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var s: v.staff || ({})
    property var one: s.one || ({})
    property bool picked: !!one.name

    Header { app: screen.app; title: "ADMIN  \u00b7  Staff"; admin: true; bannerRight: 632 }
    Btn { x: 640; y: 4; width: 88; height: 48; text: "Admin"; onTapped: screen.app.go("admin") }
    Btn { x: 736; y: 4; width: 104; height: 48; text: "Settings"; onTapped: screen.app.go("settings") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }

    Label {
        x: 16; y: 72; width: 488
        wrapMode: Text.WordWrap
        font.pixelSize: Theme.fontMd
        color: Theme.textMuted
        text: "Cashiers who can sign in on the till. Past sales keep the name recorded when they were made."
    }

    Column {
        x: 16; y: 124; spacing: 10
        enabled: !screen.v.editingStaffLimit
        Repeater {
            model: screen.s.rows || []
            Rectangle {
                width: 488; height: 68; radius: Theme.radiusMd
                color: modelData.on ? Theme.selected : Theme.surface
                border.color: modelData.on ? color : Theme.border
                Label {
                    x: 14; y: 10; width: 460
                    font.pixelSize: Theme.fontBody; font.bold: true
                    elide: Text.ElideRight
                    color: modelData.on ? Theme.textOnDark : Theme.textPrimary
                    text: modelData.name
                }
                Label {
                    x: 14; y: 38; width: 460
                    font.pixelSize: Theme.fontBodySm
                    elide: Text.ElideRight
                    color: modelData.on ? Theme.textOnSelectedMuted : Theme.textMuted
                    text: modelData.detail
                }
                MouseArea { anchors.fill: parent; onClicked: screen.app.staffPick(modelData.name) }
            }
        }
    }

    Label {
        x: 16; y: 140; width: 488
        visible: (screen.s.rows || []).length === 0
        text: "No cashiers yet."
    }

    Pager {
        x: 16; y: 696
        enabled: !screen.v.editingStaffLimit
        buttonWidth: 160; labelWidth: 152; barHeight: 56
        page: screen.s.page || 0
        pages: screen.s.pages || 1
        onTurned: function(delta) { screen.app.staffTurn(delta) }
    }

    Column {
        x: 528; y: 72; width: 480; spacing: 20
        visible: screen.picked && !screen.v.editingStaffLimit

        Row {
            spacing: 8
            Label {
                width: 344; height: 48
                verticalAlignment: Text.AlignVCenter
                font.pixelSize: Theme.fontHeading; font.bold: true
                elide: Text.ElideRight
                text: screen.one.name || ""
            }
            Btn { width: 128; height: 48; text: "Rename"; onTapped: screen.app.staffRename() }
        }

        Column {
            spacing: 8
            Label { font.pixelSize: Theme.fontMd; color: Theme.textPrimary; text: "Passcode" }
            Row {
                spacing: 12
                Btn {
                    width: 234; height: 56
                    text: screen.one.set ? "Change" : "Set"
                    onTapped: screen.app.choosePasscode(screen.one.name)
                }
                Btn {
                    width: 234; height: 56
                    text: "Remove"
                    enabled: !!screen.one.set
                    onTapped: screen.app.removePasscode(screen.one.name)
                }
            }
        }

        Column {
            spacing: 8
            Btn {
                width: 480; height: 56
                primary: !screen.one.active
                text: screen.one.active ? "Active on till. Tap to deactivate" : "Deactivated. Tap to reactivate"
                onTapped: screen.app.staffToggleActive()
            }
            Label {
                width: 480
                font.pixelSize: Theme.fontBodySm
                wrapMode: Text.WordWrap
                color: Theme.textMuted
                text: "Deactivating hides this cashier from the Start screen while keeping all past sales and reports."
            }
        }
    }

    Column {
        x: 528; y: 400; width: 480; spacing: 8
        visible: !screen.v.editingStaffLimit
        Label { font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Store-wide staff rule" }
        Btn {
            width: 480; height: 56
            text: "Staff discount limit: " + screen.v.staffLimit
            onTapped: screen.app.editStaffDiscountLimit()
        }
        Label {
            width: 480
            font.pixelSize: Theme.fontBodySm
            wrapMode: Text.WordWrap
            color: Theme.textMuted
            text: "Maximum discount any cashier can apply without an admin passcode. Set to 0% for admin only."
        }
    }

    Item {
        x: 528
        y: 80
        visible: !!screen.v.editingStaffLimit
        Label { width: 480; wrapMode: Text.WordWrap; text: "Staff discount limit (0 means admin only)" }
        Label { y: 28; font.pixelSize: Theme.fontDisplayLg; text: (screen.v.entry || "0") + "%" }
        Keypad { app: screen.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 72; primary: true; text: "Save limit"; enabled: screen.v.entry !== ""; onTapped: screen.app.saveStaffDiscountLimit() }
        }
        Label { y: 520; width: 480; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.v.message }
    }

    Label {
        visible: !screen.v.editingStaffLimit
        x: 528; y: 616; width: 480; height: 68
        verticalAlignment: Text.AlignBottom
        wrapMode: Text.WordWrap
        color: Theme.danger
        font.bold: true
        text: screen.v.message
    }

    Btn {
        visible: !screen.v.editingStaffLimit
        x: 788; y: 696; width: 220; height: 56
        selected: true
        text: "Add staff member"
        onTapped: screen.app.staffAdd()
    }
}
