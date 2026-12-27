pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var a: screen.v.admin
    Header { app: screen.app; title: "ADMIN  \u00b7  Products"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }
    Row {
        x: 8
        y: 64
        spacing: 8
        Repeater {
            model: ["Products", "Sales", "Payouts", "Reports", "Settings"]
            Btn {
                required property var modelData
                width: 195
                text: modelData === "Reports" ? "Close day" : modelData
                selected: modelData === "Products"
                enabled: modelData !== "Payouts" && !(screen.v.saves && modelData === "Reports")
                onTapped: {
                    if (modelData === "Reports") screen.app.go("close")
                    if (modelData === "Sales") screen.app.go("refund")
                    if (modelData === "Settings") screen.app.go("settings")
                }
            }
        }
    }
    Column {
        x: 8
        y: 128
        spacing: 8
        Repeater {
            model: screen.a.list
            Btn {
                required property var modelData
                width: 500
                height: 62
                size: 17
                selected: modelData.on
                text: modelData.name + "   " + modelData.price
                onTapped: screen.app.pick(modelData.key)
            }
        }
    }
    Row {
        x: 8
        y: 696
        spacing: 8
        Btn { width: 160; height: 64; text: "Previous"; enabled: screen.a.page > 0; onTapped: screen.app.turnAdmin(-1) }
        Label { width: 164; height: 64; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; text: "Page " + (screen.a.page + 1) + " of " + screen.a.pages }
        Btn { width: 160; height: 64; text: "Next"; enabled: screen.a.page + 1 < screen.a.pages; onTapped: screen.app.turnAdmin(1) }
    }
    Item {
        x: 532
        y: 128
        width: 480
        height: 630
        property bool busy: screen.a.pricing || screen.a.correcting || !!screen.a.editingTare
        id: detail
        Label { width: 344; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; font.pixelSize: 26; font.bold: true; text: screen.a.newName ? "New: " + screen.a.newName : screen.a.name }
        Btn { x: 360; width: 120; height: 56; visible: !detail.busy; text: "Rename"; onTapped: screen.app.renameProduct() }

        Column {
            y: 76
            spacing: 8
            visible: !detail.busy
            Row {
                spacing: 8
                Btn { width: 232; height: 64; size: 24; text: screen.a.price; onTapped: screen.app.editPrice() }
                Btn { width: 240; height: 64; enabled: screen.a.taxOn; text: screen.a.taxOn ? screen.a.taxChoice : "Tax is off"; onTapped: screen.app.cycleTax() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 64; text: "Category: " + screen.a.category; onTapped: screen.app.cycleCategory() }
                Btn { width: 240; height: 64; selected: screen.a.weighed; text: screen.a.weighed ? "Sold by weight: yes" : "Sold by weight: no"; onTapped: screen.app.toggleWeighed() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 64; selected: screen.a.voucherOk; text: screen.a.voucherName + (screen.a.voucherOk ? ": yes" : ": no"); onTapped: screen.app.toggleVoucherOk() }
                Btn { width: 240; height: 64; selected: screen.a.hidden; text: screen.a.hidden ? "Hidden from sale screen" : "On the sale screen"; onTapped: screen.app.toggleHidden() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 64; selected: screen.a.counted; text: screen.a.counted ? "Count stock: on" : "Count stock: off"; onTapped: screen.app.toggleCounted() }
                Btn { width: 240; height: 64; visible: !!screen.a.weighed; text: "Default tare: " + (screen.a.tareText || "none"); onTapped: screen.app.editTare() }
            }
            Label { visible: screen.a.counted; font.pixelSize: 26; text: "In stock: " + screen.a.stock }
            Row {
                spacing: 8
                visible: screen.a.counted
                Btn { width: 152; height: 64; text: "Receive 1"; onTapped: screen.app.receive(1) }
                Btn { width: 152; height: 64; text: "Receive 12"; onTapped: screen.app.receive(12) }
                Btn { width: 152; height: 64; text: "Correct"; onTapped: screen.app.startCorrection() }
            }
        }
        Row {
            y: 484
            spacing: 8
            visible: !detail.busy
            Btn { width: 156; height: 64; text: "Import CSV"; onTapped: screen.app.go("import") }
            Btn { width: 156; height: 64; text: "Export template"; onTapped: screen.app.exportTemplate() }
            Btn { width: 152; height: 64; text: "Export CSV"; onTapped: screen.app.exportCatalog() }
        }
        Btn { y: 560; width: 232; height: 64; primary: true; visible: !detail.busy; text: "New product"; onTapped: screen.app.newProduct() }
        Label { x: 244; y: 560; width: 236; wrapMode: Text.WordWrap; color: screen.v.message ? "#a3261b" : "#14633f"; font.bold: true; text: screen.v.message || screen.v.adminNotice }

        Item {
            y: 76
            visible: detail.busy
            Label { font.pixelSize: 32; text: screen.a.editingTare ? "Default tare (" + (screen.a.unit || "") + "): " + (screen.v.entry || "0") : screen.a.correcting ? "Counted " + (screen.v.entry || "0") : "Price $" + (screen.v.entry || "0") }
            Keypad { app: screen.app; y: 56; keyHeight: 64 }
            Btn { y: 352; width: 328; height: 64; primary: true; text: screen.a.editingTare ? "Save tare" : screen.a.correcting ? "Save count" : "Save price"; enabled: screen.v.entry !== ""; onTapped: screen.a.editingTare ? screen.app.saveTare() : screen.a.correcting ? screen.app.saveCorrection() : screen.app.savePrice() }
            Btn { x: 336; y: 352; width: 128; height: 64; text: "Cancel"; onTapped: screen.app.pick(screen.a.key) }
        }
    }
}
