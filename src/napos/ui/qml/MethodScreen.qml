import QtQuick

// The ways of paying the owner sets up beside cash, cards and invoices, and the rules of each.
Item {
    id: screen
    property var v: app.view
    property var m: v.methods
    property var one: m.one || ({})
    property bool picked: !!one.name && !m.pricing
    Header { title: "ADMIN  \u00b7  Other payment methods"; admin: true; bannerRight: 632 }
    Btn { x: 640; y: 4; width: 88; height: 48; enabled: !screen.v.saving; text: "Admin"; onTapped: app.go("admin") }
    Btn { x: 736; y: 4; width: 104; height: 48; enabled: !screen.v.saving; text: "Settings"; onTapped: app.go("settings") }
    Btn { x: 848; y: 4; width: 168; height: 48; enabled: !screen.v.saving; text: "Back to sales"; onTapped: app.go("sell") }
    Label { x: 16; y: 72; width: 480; wrapMode: Text.WordWrap; color: "#4a545e"; text: "Vouchers, certificates and any other payment method. Each is kept apart in the reports." }
    Column {
        x: 8; y: 128; spacing: 8
        Repeater {
            model: screen.m.rows || []
            Rectangle {
                width: 500; height: 62; radius: 8
                color: modelData.on ? "#1f3b57" : "white"
                border.color: modelData.on ? color : "#8b949e"
                Label { x: 12; y: 8; width: 476; font.pixelSize: 20; font.bold: true; color: modelData.on ? "white" : "#16202a"; text: modelData.name }
                Label { x: 12; y: 36; width: 476; font.pixelSize: 16; color: modelData.on ? "white" : "#4a545e"; text: modelData.detail }
                MouseArea { anchors.fill: parent; onClicked: app.methodPick(modelData.key) }
            }
        }
    }
    Label { x: 16; y: 144; width: 480; visible: (screen.m.rows || []).length === 0; text: "None yet." }
    Pager {
        x: 8; y: 696; buttonWidth: 160; labelWidth: 164; barHeight: 64
        page: screen.m.page || 0
        pages: screen.m.pages || 1
        onTurned: function(delta) { app.methodTurn(delta) }
    }

    Column {
        x: 532; y: 72; width: 480; spacing: 8
        visible: screen.picked
        Row {
            spacing: 8
            Label { width: 344; height: 48; verticalAlignment: Text.AlignVCenter; font.pixelSize: 24; font.bold: true; text: screen.one.name || "" }
            Btn { width: 128; height: 48; text: "Rename"; onTapped: app.methodRename() }
        }
        Row {
            spacing: 8
            Btn { width: 236; height: 60; selected: !!screen.one.face; text: screen.one.face ? "Vouchers of " + screen.one.face : "Vouchers of one value"; onTapped: app.methodTypeFace() }
            Btn { width: 236; height: 60; selected: !screen.one.face; text: "Any amount"; onTapped: app.methodAnyAmount() }
        }
        Btn { width: 480; height: 60; selected: !!screen.one.restricted; text: screen.one.restricted ? "Pays only for marked products: yes" : "Pays only for marked products: no"; onTapped: app.methodToggle("restricted") }
        Label { width: 480; visible: !!screen.one.marked; font.pixelSize: 16; wrapMode: Text.WordWrap; color: "#4a545e"; text: screen.one.marked || "" }
        Btn { width: 480; height: 60; enabled: !screen.one.formFixed; selected: !!screen.one.sameForm; text: screen.one.sameForm ? "Refunded only in this method: yes" : "Refunded only in this method: no, as cash"; onTapped: app.methodToggle("same_form") }
        Label { width: 480; visible: !!screen.one.formFixed; font.pixelSize: 16; wrapMode: Text.WordWrap; color: "#4a545e"; text: screen.one.formFixed || "" }
        Btn { width: 480; height: 60; enabled: !screen.one.changeBarred; selected: !!screen.one.change; text: screen.one.change ? "Gives change in cash: yes" : "Gives change in cash: no"; onTapped: app.methodToggle("change") }
        Label { width: 480; visible: !!screen.one.changeBarred; font.pixelSize: 16; wrapMode: Text.WordWrap; color: "#4a545e"; text: screen.one.changeBarred || "" }
        Btn { width: 480; height: 60; primary: !screen.one.active; text: screen.one.active ? "In use. Tap to switch it off" : "Off. Tap to use it"; onTapped: app.methodToggle("active") }
        Label { width: 480; font.pixelSize: 16; wrapMode: Text.WordWrap; color: "#4a545e"; text: "Sales already made keep the rules they were made with." }
    }
    Item {
        x: 532; y: 72
        visible: !!screen.m.pricing
        Label { width: 480; font.pixelSize: 24; font.bold: true; text: "What one " + (screen.one.name || "") + " is worth" }
        Label { y: 40; font.pixelSize: 40; text: "$" + (screen.v.entry || "0") }
        Keypad { y: 100; keyHeight: 64 }
        Btn { y: 396; width: 328; height: 64; primary: true; text: "Save the value"; enabled: screen.v.entry !== "" && !screen.v.saving; onTapped: app.methodSaveFace() }
        Btn { x: 336; y: 396; width: 128; height: 64; enabled: !screen.v.saving; text: "Cancel"; onTapped: app.methodPick(screen.v.methods.key) }
    }
    Label { x: 532; y: 632; width: 480; height: 56; verticalAlignment: Text.AlignBottom; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    Btn { x: 532; y: 696; width: 480; height: 64; primary: !screen.picked; visible: !screen.m.pricing; text: "New payment method"; onTapped: app.methodAdd() }
}
