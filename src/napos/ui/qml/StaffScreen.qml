import QtQuick

// Cashiers who can sign in on the till: add, rename, passcodes, and soft deactivation.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var s: v.staff || ({})
    property var one: s.one || ({})
    property bool picked: !!one.name
    readonly property bool editing: !!(v.editingStaffLimit || v.editingPayoutLimit)

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Staff"
        backText: "Settings"
        onBack: screen.app.go("settings")
    }

    Label {
        x: 16; y: 72; width: 488
        wrapMode: Text.WordWrap
        font.pixelSize: Theme.fontMd
        color: Theme.textMuted
        text: "Cashiers who can sign in on the till. Past sales keep the name recorded when they were made."
    }

    Column {
        x: 16; y: 124; spacing: 10
        enabled: !screen.editing
        Repeater {
            model: screen.s.rows || []
            ListRow {
                width: 488; height: 68
                selected: !!modelData.on
                onTapped: screen.app.staffPick(modelData.name)
                Label {
                    x: 14; y: 10; width: 460
                    font.pixelSize: Theme.fontBody; font.bold: true
                    elide: Text.ElideRight
                    color: Theme.textPrimary
                    text: modelData.name
                }
                Label {
                    x: 14; y: 38; width: 460
                    font.pixelSize: Theme.fontBodySm
                    elide: Text.ElideRight
                    color: Theme.textMuted
                    text: modelData.detail
                }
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
        buttonWidth: 160; labelWidth: 152; barHeight: 56
        page: screen.s.page || 0
        pages: screen.s.pages || 1
        controlsEnabled: !screen.editing
        onTurned: function(delta) { screen.app.staffTurn(delta) }
    }

    Column {
        x: 528; y: 72; width: 480; spacing: 20
        visible: screen.picked && !screen.editing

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

    Label {
        x: 528; y: 556; width: 480; height: 68
        visible: !screen.editing
        verticalAlignment: Text.AlignBottom
        wrapMode: Text.WordWrap
        color: Theme.danger
        font.bold: true
        text: screen.v.message
    }

    Btn {
        x: 528; y: 696; width: 252; height: 56
        size: Theme.fontMd
        visible: !screen.editing
        text: "Staff discount limit: " + screen.v.staffLimit
        onTapped: screen.app.editStaffDiscountLimit()
    }
    Item {
        x: 528; y: 72
        visible: !!screen.v.editingStaffLimit
        Label { text: "Staff discount limit (0 means admin only)" }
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

    Btn {
        x: 528; y: 632; width: 480; height: 56
        size: Theme.fontMd
        visible: !screen.editing
        text: screen.v.payoutLimit ? "Clerks can pay out up to " + screen.v.payoutLimit : "Clerk payouts: off (admin only)"
        onTapped: screen.app.editClerkPayoutLimit()
    }
    Item {
        x: 528; y: 72
        visible: !!screen.v.editingPayoutLimit
        Label { text: "Most a clerk can pay out at once (0 means admin only)" }
        Label { y: 28; font.pixelSize: Theme.fontDisplayLg; text: screen.v.payoutLimitTyped || "" }
        Keypad { app: screen.app; y: 100 }
        Row {
            y: 436
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 72; primary: true; text: "Save limit"; enabled: screen.v.entry !== ""; onTapped: screen.app.saveClerkPayoutLimit() }
        }
        Label { y: 520; width: 480; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.v.message }
    }
    Btn {
        x: 788; y: 696; width: 220; height: 56
        enabled: !screen.editing
        selected: true
        text: "Add staff member"
        onTapped: screen.app.staffAdd()
    }
}
