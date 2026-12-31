pragma ComponentBehavior: Bound
import QtQuick

// The ways of paying the owner sets up beside cash, cards and invoices, and the rules of each.
Item {
    required property Controller app
    id: screen
    property var m: screen.app.methods.view
    property var st: screen.app.status
    property var one: m.one || ({})
    property bool picked: !!one.name && !m.pricing && !m.marking
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Other payment methods"
        backText: "Settings"
        onBack: screen.app.go("settings")
    }
    Label { x: 16; y: 72; width: 480; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "Vouchers, certificates and any other payment method. Each is kept apart in the reports." }
    Column {
        x: 8; y: 128; spacing: 8
        Repeater {
            model: screen.m.rows || []
            ListRow {
                id: delegateItem
                required property var modelData
                width: 500; height: 62
                selected: !!modelData.on
                accessibleName: (delegateItem.modelData.name || "")
                    + (delegateItem.modelData.detail ? ", " + delegateItem.modelData.detail : "")
                onTapped: screen.app.methods.methodPick(delegateItem.modelData.key)
                Label { x: 12; y: 8; width: 476; font.pixelSize: Theme.fontLg; font.bold: true; color: Theme.textPrimary; text: delegateItem.modelData.name }
                Label { x: 12; y: 36; width: 476; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: delegateItem.modelData.detail }
            }
        }
    }
    Label { x: 16; y: 144; width: 480; visible: (screen.m.rows || []).length === 0; text: "None yet." }
    Pager {
        x: 8; y: 696; buttonWidth: 160; labelWidth: 164; barHeight: 64
        page: screen.m.page || 0
        pages: screen.m.pages || 1
        onTurned: function(delta) { screen.app.methods.methodTurn(delta) }
    }

    Column {
        x: 532; y: 72; width: 480; spacing: 8
        visible: screen.picked
        Row {
            spacing: 8
            Label { width: 344; height: 48; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontHeading; font.bold: true; text: screen.one.name || "" }
            Btn { width: 128; height: 48; text: "Rename"; onTapped: screen.app.methods.methodRename() }
        }
        Row {
            spacing: 8
            Btn { width: 236; height: 56; selected: !!screen.one.face; text: screen.one.face ? "Vouchers of " + screen.one.face : "Vouchers of one value"; onTapped: screen.app.methods.methodTypeFace() }
            Btn { width: 236; height: 56; selected: !screen.one.face; text: "Any amount"; onTapped: screen.app.methods.methodAnyAmount() }
        }
        Btn { width: 480; height: 56; selected: !!screen.one.restricted; text: screen.one.restricted ? "Pays only for marked products: yes" : "Pays only for marked products: no"; onTapped: screen.app.methods.methodToggle("restricted") }
        Row {
            spacing: 8
            visible: !!screen.one.restricted
            Label { width: 296; height: 48; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontMd; wrapMode: Text.WordWrap; color: Theme.textMuted; text: screen.one.marked || "" }
            Btn { width: 176; height: 48; size: 17; text: "Mark products"; onTapped: screen.app.methods.methodOpenMarking() }
        }
        Btn { width: 480; height: 56; enabled: !screen.one.formFixed; selected: !!screen.one.sameForm; text: screen.one.sameForm ? "Refunded only in this method: yes" : "Refunded only in this method: no, as cash"; onTapped: screen.app.methods.methodToggle("same_form") }
        Label { width: 480; visible: !!screen.one.formFixed; font.pixelSize: Theme.fontMd; wrapMode: Text.WordWrap; color: Theme.textMuted; text: screen.one.formFixed || "" }
        Btn { width: 480; height: 56; enabled: !screen.one.changeBarred; selected: !!screen.one.change; text: screen.one.change ? "Gives change in cash: yes" : "Gives change in cash: no"; onTapped: screen.app.methods.methodToggle("change") }
        Label { width: 480; visible: !!screen.one.changeBarred; font.pixelSize: Theme.fontMd; wrapMode: Text.WordWrap; color: Theme.textMuted; text: screen.one.changeBarred || "" }
        Btn { width: 480; height: 56; primary: !screen.one.active; text: screen.one.active ? "In use. Tap to switch it off" : "Off. Tap to use it"; onTapped: screen.app.methods.methodToggle("active") }
        Label { width: 480; font.pixelSize: Theme.fontMd; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "Sales already made keep the rules they were made with." }
    }
    Item {
        x: 532; y: 72
        visible: !!screen.m.pricing
        Label { width: 480; font.pixelSize: Theme.fontHeading; font.bold: true; text: "What one " + (screen.one.name || "") + " is worth" }
        Label { y: 40; font.pixelSize: Theme.fontDisplayMd; text: screen.m.entryText || "" }
        Keypad { app: screen.app; y: 100; keyHeight: 64; allowDecimal: !!screen.m.allowDecimal }
        Btn { x: 0; y: 396; width: 128; height: 64; text: "Cancel"; onTapped: screen.app.methods.methodPick(screen.m.key) }
        Btn { x: 136; y: 396; width: 328; height: 64; primary: true; text: "Save the value"; enabled: screen.m.entry !== ""; onTapped: screen.app.methods.methodSaveFace() }
    }
    Item {
        x: 532; y: 72; width: 480; height: 688
        visible: !!screen.m.marking
        Row {
            spacing: 8
            Label { width: 344; height: 48; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontTitle; font.bold: true; elide: Text.ElideRight; text: "Mark products: " + (screen.one.name || "") }
            Btn { width: 128; height: 64; primary: true; text: "Done"; onTapped: screen.app.methods.methodCloseMarking() }
        }
        Label { y: 52; width: 344; height: 22; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: screen.one.marked || "" }
        Row {
            y: 76; spacing: 8
            Label { width: (screen.m.catPages || 1) > 1 ? 304 : 480; height: 48; verticalAlignment: Text.AlignVCenter; font.bold: true; font.pixelSize: Theme.fontMd; text: "By category (mark or clear all)" }
            Btn { width: 80; height: 48; size: 15; visible: (screen.m.catPages || 1) > 1; enabled: (screen.m.catPage || 0) > 0; text: "<"; onTapped: screen.app.methods.methodTurnCategories(-1) }
            Btn { width: 80; height: 48; size: 15; visible: (screen.m.catPages || 1) > 1; enabled: (screen.m.catPage || 0) + 1 < (screen.m.catPages || 1); text: ">"; onTapped: screen.app.methods.methodTurnCategories(1) }
        }
        Grid {
            y: 130; columns: 2; spacing: 8
            Repeater {
                model: screen.m.markCategories || []
                Btn {
                    required property var modelData
                    width: 236; height: 48; size: 16
                    selected: !!modelData.all
                    text: modelData.name + " (" + modelData.marked + "/" + modelData.total + ")"
                    onTapped: screen.app.methods.methodToggleCategory(modelData.name)
                }
            }
        }
        Label { y: 242; width: 480; height: 22; font.bold: true; font.pixelSize: Theme.fontMd; text: "Individual products" }
        Column {
            y: 268; spacing: 6
            Repeater {
                model: screen.m.markProducts || []
                Btn {
                    required property var modelData
                    width: 480; height: 48; size: 16
                    selected: !!modelData.on
                    text: modelData.name + (modelData.on ? "  \u2014  Yes" : "  \u2014  No")
                    onTapped: screen.app.methods.methodToggleProduct(modelData.key)
                }
            }
        }
        Pager {
            y: 624; buttonWidth: 152; labelWidth: 160; barHeight: 64
            page: screen.m.markPage || 0
            pages: screen.m.markPages || 1
            onTurned: function(delta) { screen.app.methods.methodTurnProducts(delta) }
        }
    }
    Label { x: 532; y: 632; width: 480; height: 56; verticalAlignment: Text.AlignBottom; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.st.message }
    Btn { x: 532; y: 696; width: 480; height: 64; primary: !screen.picked; visible: !screen.m.pricing && !screen.m.marking; text: "New payment method"; onTapped: screen.app.methods.methodAdd() }
}
