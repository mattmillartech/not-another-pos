import QtQuick

Item {
    property var v: app.view
    property var a: v.admin
    Header { title: "ADMIN  \u00b7  Products"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; enabled: !v.saving; onTapped: app.go("sell") }
    Row {
        x: 8
        y: 64
        spacing: 8
        Repeater {
            model: ["Products", "Sales", "Payouts", "Reports", "Settings"]
            Btn {
                width: 195
                text: modelData === "Reports" ? "Close day" : modelData
                selected: modelData === "Products"
                enabled: !v.saving && modelData !== "Payouts" && !(v.saves && modelData === "Reports")
                onTapped: {
                    if (modelData === "Reports") app.go("close")
                    if (modelData === "Sales") app.go("refund")
                    if (modelData === "Settings") app.go("settings")
                }
            }
        }
    }
    Column {
        x: 8
        y: 128
        spacing: 8
        Repeater {
            model: a.list
            Btn {
                width: 500
                height: 62
                size: 17
                selected: modelData.on
                text: modelData.name + "   " + modelData.price
                onTapped: app.pick(modelData.key)
            }
        }
    }
    Row {
        x: 8
        y: 696
        spacing: 8
        Btn { width: 160; height: 64; text: "Previous"; enabled: a.page > 0; onTapped: app.turnAdmin(-1) }
        Label { width: 164; height: 64; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; text: "Page " + (a.page + 1) + " of " + a.pages }
        Btn { width: 160; height: 64; text: "Next"; enabled: a.page + 1 < a.pages; onTapped: app.turnAdmin(1) }
    }
    Item {
        x: 532
        y: 128
        width: 480
        height: 630
        property bool busy: a.pricing || a.correcting || !!a.editingTare
        id: detail
        Label { width: 344; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; font.pixelSize: 26; font.bold: true; text: a.newName ? "New: " + a.newName : a.name }
        Btn { x: 360; width: 120; height: 56; visible: !detail.busy; enabled: !v.saving; text: "Rename"; onTapped: app.renameProduct() }

        Column {
            y: 76
            spacing: 8
            visible: !detail.busy
            Row {
                spacing: 8
                Btn { width: 232; height: 64; size: 24; enabled: !v.saving; text: a.price; onTapped: app.editPrice() }
                Btn { width: 240; height: 64; enabled: a.taxOn && !v.saving; text: a.taxOn ? a.taxChoice : "Tax is off"; onTapped: app.cycleTax() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 64; enabled: !v.saving; text: "Category: " + a.category; onTapped: app.cycleCategory() }
                Btn { width: 240; height: 64; enabled: !v.saving; selected: a.weighed; text: a.weighed ? "Sold by weight: yes" : "Sold by weight: no"; onTapped: app.toggleWeighed() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 64; enabled: !v.saving; selected: a.voucherOk; text: a.voucherName + (a.voucherOk ? ": yes" : ": no"); onTapped: app.toggleVoucherOk() }
                Btn { width: 240; height: 64; enabled: !v.saving; selected: a.hidden; text: a.hidden ? "Hidden from sale screen" : "On the sale screen"; onTapped: app.toggleHidden() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 64; enabled: !v.saving; selected: a.counted; text: a.counted ? "Count stock: on" : "Count stock: off"; onTapped: app.toggleCounted() }
                Btn { width: 240; height: 64; visible: !!a.weighed; enabled: !v.saving; text: "Default tare: " + (a.tareText || "none"); onTapped: app.editTare() }
            }
            Label { visible: a.counted; font.pixelSize: 26; text: "In stock: " + a.stock }
            Row {
                spacing: 8
                visible: a.counted
                Btn { width: 152; height: 64; enabled: !v.saving; text: "Receive 1"; onTapped: app.receive(1) }
                Btn { width: 152; height: 64; enabled: !v.saving; text: "Receive 12"; onTapped: app.receive(12) }
                Btn { width: 152; height: 64; enabled: !v.saving; text: "Correct"; onTapped: app.startCorrection() }
            }
        }
        Row {
            y: 484
            spacing: 8
            visible: !detail.busy
            Btn { width: 156; height: 64; enabled: !v.saving; text: "Import CSV"; onTapped: app.go("import") }
            Btn { width: 156; height: 64; enabled: !v.saving; text: "Export template"; onTapped: app.exportTemplate() }
            Btn { width: 152; height: 64; enabled: !v.saving; text: "Export CSV"; onTapped: app.exportCatalog() }
        }
        Btn { y: 560; width: 232; height: 64; primary: true; visible: !detail.busy; enabled: !v.saving; text: "New product"; onTapped: app.newProduct() }
        Label { x: 244; y: 560; width: 236; wrapMode: Text.WordWrap; color: v.message ? "#a3261b" : "#14633f"; font.bold: true; text: v.message || v.adminNotice }

        Item {
            y: 76
            visible: detail.busy
            Label { font.pixelSize: 32; text: a.editingTare ? "Default tare (" + (a.unit || "") + "): " + (v.entry || "0") : a.correcting ? "Counted " + (v.entry || "0") : "Price $" + (v.entry || "0") }
            Keypad { y: 56; keyHeight: 64 }
            Btn { y: 352; width: 328; height: 64; primary: true; text: a.editingTare ? "Save tare" : a.correcting ? "Save count" : "Save price"; enabled: v.entry !== "" && !v.saving; onTapped: a.editingTare ? app.saveTare() : a.correcting ? app.saveCorrection() : app.savePrice() }
            Btn { x: 336; y: 352; width: 128; height: 64; enabled: !v.saving; text: "Cancel"; onTapped: app.pick(a.key) }
        }
    }
}
