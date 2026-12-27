import QtQuick

Item {
    property var v: app.view
    property var a: v.admin
    Header { title: "ADMIN  \u00b7  Products"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }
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
                enabled: modelData !== "Payouts" && !(v.saves && (modelData === "Sales" || modelData === "Reports"))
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
        Label { width: 480; wrapMode: Text.WordWrap; font.pixelSize: 28; font.bold: true; text: a.name }
        Label { y: 90; text: "Price" }
        Btn { y: 116; width: 200; height: 64; size: 24; text: a.price; selected: a.pricing; onTapped: app.editPrice() }
        Btn { x: 216; y: 116; width: 264; height: 64; visible: !a.pricing; enabled: a.taxOn; text: a.taxOn ? a.taxChoice : "Tax is off"; onTapped: app.cycleTax() }
        Item {
            y: 196
            visible: a.pricing
            Label { font.pixelSize: 36; text: "New price $" + (v.entry || "0") }
            Keypad { y: 56; keyHeight: 64 }
            Btn { y: 352; width: 328; height: 64; primary: true; text: "Save price"; enabled: v.entry !== ""; onTapped: app.savePrice() }
            Btn { x: 336; y: 352; width: 128; height: 64; text: "Cancel"; onTapped: app.pick(a.key) }
        }
        Btn { y: 230; visible: !a.pricing; width: 320; height: 64; selected: a.counted; text: a.counted ? "Count stock: on" : "Count stock: off"; onTapped: app.toggleCounted() }
        Label { y: 320; visible: a.counted && !a.pricing; font.pixelSize: 28; text: "In stock: " + a.stock }
        Row {
            y: 372
            spacing: 8
            visible: a.counted && !a.pricing
            Btn { width: 156; height: 64; text: "Receive 1"; onTapped: app.receive(1) }
            Btn { width: 156; height: 64; text: "Receive 12"; onTapped: app.receive(12) }
            Btn { width: 152; height: 64; text: "Correct"; enabled: false }
        }
    }
    Label { x: 16; y: 730; width: 500; color: "#a3261b"; font.bold: true; text: v.message }
}
