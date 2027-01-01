pragma ComponentBehavior: Bound
import QtQuick

// The payees, kinds of payee and rates, which the owner sets up.
Item {
    required property Controller app
    id: screen
    property var st: screen.app.status
    property var p: screen.app.payouts.view
    property string tab: p.tab || ""
    property var one: p.picked || ({})
    property bool picked: !!one.name && !p.pricing
    property string thing: tab === "payees" ? "payee" : tab === "kinds" ? "kind" : "rate"
    Column {
        x: 8; y: 128; spacing: 8
        Repeater {
            model: screen.p.rows || []
            Btn { required property var modelData; width: 500; height: 62; selected: modelData.on; text: modelData.name + (modelData.detail ? "   " + modelData.detail : ""); onTapped: screen.app.payouts.payoutPick(modelData.id) }
        }
    }
    Label {
        x: 16; y: 144; width: 480; wrapMode: Text.WordWrap
        visible: (screen.p.rows || []).length === 0
        text: screen.tab === "kinds" ? "No kinds of payee yet. Pickers, staff and suppliers are kinds."
            : screen.tab === "payees" ? (screen.p.canAdd ? "Nobody to pay yet." : "Add a kind of payee first, under Kinds.")
            : "No rates yet. A rate is what one hour, quart or load pays."
    }
    Pager {
        x: 8; y: 696; buttonWidth: 160; labelWidth: 164; barHeight: 64
        page: screen.p.page || 0
        pages: screen.p.pages || 1
        onTurned: function(delta) { screen.app.payouts.payoutTurn(screen.tab, delta) }
    }

    Column {
        x: 532; y: 128; width: 480; spacing: 8
        visible: screen.picked
        Label { width: 480; height: 40; font.pixelSize: Theme.fontHeading; font.bold: true; text: screen.one.name || "" }
        Btn { width: 480; height: 64; visible: screen.tab === "rates"; size: 20; text: "Change the price"; onTapped: screen.app.payouts.payoutPrice() }
        Btn { width: 480; height: 64; text: screen.tab === "rates" ? "Pays for: " + (screen.one.unit || "") : "Rename"; onTapped: screen.app.payouts.payoutRename() }
        Btn { width: 480; height: 64; visible: screen.tab !== "kinds"; text: (screen.tab === "rates" ? "For: " : "Kind: ") + (screen.one.detail || ""); onTapped: screen.app.payouts.payoutNextKind() }
        Btn { width: 480; height: 64; visible: screen.tab === "kinds"; selected: !!screen.one.bringsStock; text: screen.one.bringsStock ? "Brings stock: yes" : "Brings stock: no"; onTapped: screen.app.payouts.payoutBringsStock() }
        Btn { width: 480; height: 64; primary: !screen.one.active; text: screen.one.active ? "In use. Tap to switch it off" : "Off: not offered when paying"; onTapped: screen.app.payouts.payoutActive() }
        Btn { width: 480; height: 64; danger: true; selected: !!screen.one.deleting; text: screen.one.deleting ? "Tap again to delete" : "Delete"; onTapped: screen.app.payouts.payoutDelete() }
        Label { width: 480; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "Payouts already made keep the names and rates they were made with." }
    }
    Item {
        x: 532; y: 128
        visible: !!screen.p.pricing
        Label { width: 480; font.pixelSize: Theme.fontHeading; font.bold: true; text: "What one " + (screen.p.newUnit || screen.one.unit || "") + " pays" }
        Label { y: 40; font.pixelSize: Theme.fontDisplayMd; text: (screen.app.currency && screen.app.currency.entry) || "" }
        Keypad { app: screen.app; y: 100; keyHeight: 64; allowDecimal: !!(screen.app.currency && screen.app.currency.allowDecimal) }
        Btn { x: 0; y: 396; width: 128; height: 64; text: "Cancel"; onTapped: screen.app.payouts.payoutPick(0) }
        Btn { x: 136; y: 396; width: 328; height: 64; primary: true; text: "Save rate"; enabled: (screen.p.entry || "") !== ""; onTapped: screen.app.payouts.payoutSavePrice() }
    }
    Label { x: 532; y: 620; width: 480; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.st.message }
    Btn { x: 532; y: 696; width: 480; height: 64; primary: true; visible: !screen.p.pricing; enabled: !!screen.p.canAdd; text: "New " + screen.thing; onTapped: screen.app.payouts.payoutAdd() }
}
