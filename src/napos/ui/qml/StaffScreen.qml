pragma ComponentBehavior: Bound
import QtQuick

// Cashiers who can sign in on the till: add, rename, passcodes, and soft deactivation.
Item {
    required property Controller app
    id: screen
    property var v: screen.app.view
    property var s: v.staff || ({})
    property var one: s.one || ({})
    property bool picked: !!one.name
    property var c: v.clerkLimits || ({})
    readonly property bool editing: !!(v.editingStaffLimit || v.editingPayoutLimit)
    property string armedAction: ""
    readonly property string pickedName: one.name || ""
    readonly property bool payoutPanelOpen: !!v.payoutPanel
    readonly property bool passcodeSet: !!one.set
    readonly property bool clerkActive: !!one.active

    onPickedNameChanged: armedAction = ""
    onEditingChanged: if (editing) armedAction = ""
    onPayoutPanelOpenChanged: if (payoutPanelOpen) armedAction = ""
    onPasscodeSetChanged: if (!passcodeSet && armedAction === "removePasscode") armedAction = ""
    onClerkActiveChanged: if (!clerkActive && armedAction === "deactivate") armedAction = ""
    onVisibleChanged: if (!visible) armedAction = ""

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Staff"
        backText: "Settings"
        onBack: {
            screen.armedAction = ""
            screen.app.go("settings")
        }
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
                id: delegateItem
                required property var modelData
                width: 488; height: 68
                selected: !!modelData.on
                accessibleName: (delegateItem.modelData.name || "")
                    + (delegateItem.modelData.detail ? ", " + delegateItem.modelData.detail : "")
                onTapped: {
                    screen.armedAction = ""
                    screen.app.staff.pick(modelData.name)
                }
                Label {
                    x: 14; y: 10; width: 460
                    font.pixelSize: Theme.fontBody; font.bold: true
                    elide: Text.ElideRight
                    color: Theme.textPrimary
                    text: delegateItem.modelData.name
                }
                Label {
                    x: 14; y: 38; width: 460
                    font.pixelSize: Theme.fontBodySm
                    elide: Text.ElideRight
                    color: Theme.textMuted
                    text: delegateItem.modelData.detail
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
        onTurned: function(delta) {
            screen.armedAction = ""
            screen.app.staff.turn(delta)
        }
    }

    Column {
        x: 528; y: 72; width: 480; spacing: 20
        visible: screen.picked && !screen.editing && !screen.v.payoutPanel

        Row {
            spacing: 8
            Label {
                width: 344; height: 48
                verticalAlignment: Text.AlignVCenter
                font.pixelSize: Theme.fontHeading; font.bold: true
                elide: Text.ElideRight
                text: screen.one.name || ""
            }
            Btn {
                width: 128; height: 48; text: "Rename"
                onTapped: {
                    screen.armedAction = ""
                    screen.app.staff.rename()
                }
            }
        }

        Column {
            spacing: 8
            Label { font.pixelSize: Theme.fontMd; color: Theme.textPrimary; text: "Passcode" }
            Row {
                spacing: 12
                Btn {
                    width: 234; height: 56
                    text: screen.one.set ? "Change" : "Set"
                    onTapped: {
                        screen.armedAction = ""
                        screen.app.choosePasscode(screen.one.name)
                    }
                }
                Btn {
                    width: 234; height: 56
                    danger: true
                    selected: screen.armedAction === "removePasscode"
                    text: screen.armedAction === "removePasscode" ? "Tap again to remove" : "Remove"
                    enabled: !!screen.one.set
                    onTapped: {
                        if (screen.armedAction === "removePasscode") {
                            screen.armedAction = ""
                            screen.app.removePasscode(screen.one.name)
                        } else {
                            screen.armedAction = "removePasscode"
                        }
                    }
                }
            }
        }

        Column {
            spacing: 8
            Btn {
                width: 480; height: 56
                primary: !screen.one.active
                danger: !!screen.one.active
                selected: !!screen.one.active && screen.armedAction === "deactivate"
                text: !screen.one.active ? "Deactivated. Tap to reactivate"
                    : screen.armedAction === "deactivate" ? "Tap again to deactivate"
                    : "Active on till. Tap to deactivate"
                onTapped: {
                    if (!screen.one.active) {
                        screen.armedAction = ""
                        screen.app.staff.toggleActive()
                    } else if (screen.armedAction === "deactivate") {
                        screen.armedAction = ""
                        screen.app.staff.toggleActive()
                    } else {
                        screen.armedAction = "deactivate"
                    }
                }
            }
            Label {
                width: 480
                font.pixelSize: Theme.fontBodySm
                wrapMode: Text.WordWrap
                color: Theme.textMuted
                text: "Deactivating hides this cashier from the Start screen while keeping all past sales and reports."
            }
        }

        Column {
            spacing: 8
            visible: !!screen.c.name
            Label { font.pixelSize: Theme.fontMd; color: Theme.textPrimary; text: "Allowances for this cashier" }
            Row {
                spacing: 12
                Btn {
                    width: 234; height: 56
                    text: "Discount limit: " + (screen.c.discountLimit || "")
                    onTapped: {
                        screen.armedAction = ""
                        screen.app.editOwnStaffDiscountLimit()
                    }
                }
                Btn {
                    width: 234; height: 56
                    enabled: !!screen.c.discountOwn
                    text: "Use everyone's"
                    onTapped: {
                        screen.armedAction = ""
                        screen.app.staff.shareOwnStaffDiscountLimit()
                    }
                }
            }
            Btn {
                width: 480; height: 56
                selected: !!screen.c.refundAllowed
                text: screen.c.refundAllowed ? "Can do refunds: yes" : "Can do refunds: no"
                onTapped: {
                    screen.armedAction = ""
                    screen.app.staff.toggleClerkRefund()
                }
            }
        }
    }

    Label {
        x: 528; y: 556; width: 480; height: 68
        visible: !screen.editing
        verticalAlignment: Text.AlignBottom
        wrapMode: Text.WordWrap
        color: screen.v.messageGood ? Theme.primary : Theme.danger
        font.bold: true
        text: screen.v.message
    }

    Btn {
        x: 528; y: 696; width: 252; height: 56
        size: Theme.fontMd
        visible: !screen.editing && !screen.v.payoutPanel
        text: "Staff discount limit: " + screen.v.staffLimit
        onTapped: {
            screen.armedAction = ""
            screen.app.editStaffDiscountLimit()
        }
    }
    Item {
        x: 528; y: 72
        visible: !!screen.v.editingStaffLimit
        Label {
            width: 480
            text: screen.v.editingOwnDiscount
                ? "Staff discount limit for " + (screen.c.name || "") + " (0 means admin only)"
                : "Staff discount limit (0 means admin only)"
        }
        Label {
            y: 26; width: 480
            font.pixelSize: Theme.fontMd
            color: Theme.textMuted
            text: "Current limit: " + (screen.v.editingOwnDiscount ? (screen.c.discountLimit || "") : (screen.v.staffLimit || ""))
        }
        Label { y: 52; font.pixelSize: Theme.fontDisplayLg; text: (screen.v.entry || "0") + "%" }
        Keypad { app: screen.app; y: 120 }
        Row {
            y: 452
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 72; primary: true; text: "Save limit"; enabled: screen.v.entry !== ""; onTapped: screen.app.saveStaffDiscountLimit() }
        }
        Label {
            y: 536; width: 480
            wrapMode: Text.WordWrap
            color: screen.v.messageGood ? Theme.primary : Theme.danger
            font.bold: true
            text: screen.v.message
        }
    }

    Btn {
        x: 528; y: 632; width: 480; height: 56
        size: Theme.fontMd
        visible: !screen.editing && !screen.v.payoutPanel
        text: screen.c.per === "Off" ? "Clerk payouts: off (admin only)" : "Clerk payouts: up to " + (screen.c.per || "")
        onTapped: {
            screen.armedAction = ""
            screen.app.openClerkPayouts()
        }
    }
    Item {
        x: 528; y: 72
        visible: !!screen.v.payoutPanel && !screen.editing
        Label { font.pixelSize: Theme.fontHeading; font.bold: true; text: "Clerk payouts" }
        Label { y: 40; width: 480; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "Above a limit, an admin's passcode is needed." }
        Label { y: 88; font.bold: true; text: "Everyone" }
        Btn { y: 116; width: 480; height: 56; text: "One payout: " + (screen.c.per || ""); onTapped: screen.app.editClerkPayoutLimit("per") }
        Btn { y: 184; width: 480; height: 56; text: "One day: " + (screen.c.day || ""); onTapped: screen.app.editClerkPayoutLimit("day") }
        Item {
            y: 264
            visible: !!screen.c.name
            Label {
                width: 480
                elide: Text.ElideRight
                font.bold: true
                text: (screen.c.name || "") + (screen.c.own ? ": own limits" : ": same as everyone")
            }
            Btn { y: 28; width: 480; height: 56; text: "One payout: " + (screen.c.ownPer || ""); onTapped: screen.app.editClerkPayoutLimit("own_per") }
            Btn { y: 96; width: 480; height: 56; text: "One day: " + (screen.c.ownDay || ""); onTapped: screen.app.editClerkPayoutLimit("own_day") }
            Btn { y: 164; width: 480; height: 56; enabled: !!screen.c.own; text: "Use everyone's limits"; onTapped: screen.app.shareClerkLimits() }
        }
        Btn { y: 624; width: 252; height: 64; text: "Done"; primary: true; onTapped: screen.app.closeClerkPayouts() }
    }
    Item {
        x: 528; y: 72
        visible: !!screen.v.editingPayoutLimit
        Label {
            width: 480
            text: {
                const which = screen.v.editingPayoutLimit
                const who = String(which).startsWith("own") ? screen.c.name : "a clerk"
                return String(which).endsWith("per")
                    ? "Most " + who + " can pay out at once (0 turns it off)"
                    : "Most " + who + " can pay out in a day (0 means no limit)"
            }
        }
        Label {
            y: 26; width: 480
            font.pixelSize: Theme.fontMd
            color: Theme.textMuted
            text: {
                const which = screen.v.editingPayoutLimit
                const current = which === "per" ? screen.c.per
                    : which === "day" ? screen.c.day
                    : which === "own_per" ? screen.c.ownPer
                    : which === "own_day" ? screen.c.ownDay
                    : ""
                return "Current limit: " + (current || "")
            }
        }
        Label { y: 52; font.pixelSize: Theme.fontDisplayLg; text: screen.v.payoutLimitTyped || "" }
        Keypad { app: screen.app; y: 120 }
        Row {
            y: 452
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: screen.app.cancelStaffDiscountLimit() }
            Btn { width: 160; height: 72; primary: true; text: "Save limit"; enabled: screen.v.entry !== ""; onTapped: screen.app.saveClerkPayoutLimit() }
        }
        Label {
            y: 536; width: 480
            wrapMode: Text.WordWrap
            color: screen.v.messageGood ? Theme.primary : Theme.danger
            font.bold: true
            text: screen.v.message
        }
    }
    Btn {
        x: 788; y: 696; width: 220; height: 56
        visible: !screen.v.payoutPanel
        enabled: !screen.editing
        selected: true
        text: "Add staff member"
        onTapped: {
            screen.armedAction = ""
            screen.app.staff.add()
        }
    }
}
