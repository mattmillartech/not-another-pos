import QtQuick

// The ways of paying the owner sets up beside cash, cards and invoices, and the rules of each.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var m: v.methods
    property var one: m.one || ({})
    property bool picked: !!one.name && !m.pricing && !m.marking
    Header { app: screen.app; title: "ADMIN  \u00b7  Other payment methods"; admin: true; adminNav: true }
    AdminNavBar { app: screen.app; active: "settings" }
    SettingsNav { app: screen.app; active: "methods" }
    Label { x: 192; y: 120; width: 392; wrapMode: Text.WordWrap; font.pixelSize: 16; color: "#4a545e"; text: "Vouchers, certificates and any other payment method. Each is kept apart in the reports." }
    Column {
        x: 192; y: 188; spacing: 6
        Repeater {
            model: screen.m.rows || []
            Rectangle {
                width: 392; height: 56; radius: 8
                color: modelData.on ? "#1f3b57" : "white"
                border.color: modelData.on ? color : "#8b949e"
                Label { x: 12; y: 6; width: 368; elide: Text.ElideRight; font.pixelSize: 18; font.bold: true; color: modelData.on ? "white" : "#16202a"; text: modelData.name }
                Label { x: 12; y: 32; width: 368; elide: Text.ElideRight; font.pixelSize: 15; color: modelData.on ? "white" : "#4a545e"; text: modelData.detail }
                MouseArea { anchors.fill: parent; onClicked: screen.app.methodPick(modelData.key) }
            }
        }
    }
    Label { x: 192; y: 204; width: 392; visible: (screen.m.rows || []).length === 0; text: "None yet." }
    Pager {
        x: 192; y: 696; buttonWidth: 124; labelWidth: 128; barHeight: 56
        page: screen.m.page || 0
        pages: screen.m.pages || 1
        onTurned: function(delta) { screen.app.methodTurn(delta) }
    }

    Column {
        x: 600; y: 120; width: 416; spacing: 6
        visible: screen.picked
        Row {
            spacing: 8
            Label { width: 288; height: 48; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; font.pixelSize: 22; font.bold: true; text: screen.one.name || "" }
            Btn { width: 120; height: 48; text: "Rename"; onTapped: screen.app.methodRename() }
        }
        Row {
            spacing: 8
            Btn { width: 204; height: 50; size: 16; selected: !!screen.one.face; text: screen.one.face ? "Vouchers of " + screen.one.face : "Vouchers of one value"; onTapped: screen.app.methodTypeFace() }
            Btn { width: 204; height: 50; size: 16; selected: !screen.one.face; text: "Any amount"; onTapped: screen.app.methodAnyAmount() }
        }
        Btn { width: 416; height: 50; size: 16; selected: !!screen.one.restricted; text: screen.one.restricted ? "Pays only for marked products: yes" : "Pays only for marked products: no"; onTapped: screen.app.methodToggle("restricted") }
        Row {
            spacing: 8
            visible: !!screen.one.restricted
            Label { width: 248; height: 48; verticalAlignment: Text.AlignVCenter; font.pixelSize: 15; wrapMode: Text.WordWrap; color: "#4a545e"; text: screen.one.marked || "" }
            Btn { width: 160; height: 48; size: 16; text: "Mark products"; onTapped: screen.app.methodOpenMarking() }
        }
        Btn { width: 416; height: 50; size: 16; enabled: !screen.one.formFixed; selected: !!screen.one.sameForm; text: screen.one.sameForm ? "Refunded only in this method: yes" : "Refunded only in this method: no, as cash"; onTapped: screen.app.methodToggle("same_form") }
        Label { width: 416; visible: !!screen.one.formFixed; font.pixelSize: 15; wrapMode: Text.WordWrap; color: "#4a545e"; text: screen.one.formFixed || "" }
        Btn { width: 416; height: 50; size: 16; enabled: !screen.one.changeBarred; selected: !!screen.one.change; text: screen.one.change ? "Gives change in cash: yes" : "Gives change in cash: no"; onTapped: screen.app.methodToggle("change") }
        Label { width: 416; visible: !!screen.one.changeBarred; font.pixelSize: 15; wrapMode: Text.WordWrap; color: "#4a545e"; text: screen.one.changeBarred || "" }
        Btn { width: 416; height: 50; size: 16; primary: !screen.one.active; text: screen.one.active ? "In use. Tap to switch it off" : "Off. Tap to use it"; onTapped: screen.app.methodToggle("active") }
        Label { width: 416; font.pixelSize: 15; wrapMode: Text.WordWrap; color: "#4a545e"; text: "Sales already made keep the rules they were made with." }
    }
    Item {
        x: 600; y: 120
        visible: !!screen.m.pricing
        Label { width: 416; elide: Text.ElideRight; font.pixelSize: 22; font.bold: true; text: "What one " + (screen.one.name || "") + " is worth" }
        Label { y: 36; font.pixelSize: 40; text: "$" + (screen.v.entry || "0") }
        Keypad { app: screen.app; y: 92; keyHeight: 64 }
        Btn { y: 388; width: 280; height: 64; primary: true; text: "Save the value"; enabled: screen.v.entry !== ""; onTapped: screen.app.methodSaveFace() }
        Btn { x: 288; y: 388; width: 128; height: 64; text: "Cancel"; onTapped: screen.app.methodPick(screen.v.methods.key) }
    }
    Item {
        x: 600; y: 120; width: 416; height: 632
        visible: !!screen.m.marking
        Row {
            spacing: 8
            Label { width: 288; height: 48; verticalAlignment: Text.AlignVCenter; font.pixelSize: 20; font.bold: true; elide: Text.ElideRight; text: "Mark products: " + (screen.one.name || "") }
            Btn { width: 120; height: 48; primary: true; text: "Done"; onTapped: screen.app.methodCloseMarking() }
        }
        Label { y: 50; width: 416; height: 22; font.pixelSize: 15; color: "#4a545e"; text: screen.one.marked || "" }
        Row {
            y: 74; spacing: 8
            Label { width: (screen.m.catPages || 1) > 1 ? 264 : 416; height: 32; verticalAlignment: Text.AlignVCenter; font.bold: true; font.pixelSize: 15; text: "By category (mark or clear all)" }
            Btn { width: 68; height: 32; size: 15; visible: (screen.m.catPages || 1) > 1; enabled: (screen.m.catPage || 0) > 0; text: "<"; onTapped: screen.app.methodTurnCategories(-1) }
            Btn { width: 68; height: 32; size: 15; visible: (screen.m.catPages || 1) > 1; enabled: (screen.m.catPage || 0) + 1 < (screen.m.catPages || 1); text: ">"; onTapped: screen.app.methodTurnCategories(1) }
        }
        Grid {
            y: 110; columns: 2; spacing: 6
            Repeater {
                model: screen.m.markCategories || []
                Btn {
                    width: 205; height: 48; size: 15
                    selected: !!modelData.all
                    text: modelData.name + " (" + modelData.marked + "/" + modelData.total + ")"
                    onTapped: screen.app.methodToggleCategory(modelData.name)
                }
            }
        }
        Label { y: 220; width: 416; height: 22; font.bold: true; font.pixelSize: 15; text: "Individual products" }
        Column {
            y: 244; spacing: 6
            Repeater {
                model: screen.m.markProducts || []
                Btn {
                    width: 416; height: 48; size: 16
                    selected: !!modelData.on
                    text: modelData.name + (modelData.on ? "  \u2014  Yes" : "  \u2014  No")
                    onTapped: screen.app.methodToggleProduct(modelData.key)
                }
            }
        }
        Pager {
            y: 576; buttonWidth: 128; labelWidth: 144; barHeight: 56
            page: screen.m.markPage || 0
            pages: screen.m.markPages || 1
            onTurned: function(delta) { screen.app.methodTurnProducts(delta) }
        }
    }
    Label { x: 600; y: 636; width: 416; height: 52; verticalAlignment: Text.AlignBottom; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    Btn { x: 600; y: 696; width: 416; height: 56; primary: !screen.picked; visible: !screen.m.pricing && !screen.m.marking; text: "New payment method"; onTapped: screen.app.methodAdd() }
}
