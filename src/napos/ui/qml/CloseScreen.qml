import QtQuick

Item {
    property var v: app.view
    property var c: v.close
    Header { title: "ADMIN  \u00b7  Close day"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }
    Column {
        x: 40
        y: 72
        spacing: 8
        Repeater {
            model: [["Opening float", c.float], ["Cash sales", c.sales], ["Float top-ups", c.topUps], ["Cash refunds", c.refunds], ["Cash payouts", c.payouts], ["Cash drops", c.drops]]
            Item {
                width: 540
                height: 26
                Label { font.pixelSize: 20; text: modelData[0] }
                Label { x: 340; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: 20; text: modelData[1] }
            }
        }
        Label { font.pixelSize: 30; font.bold: true; text: "Expected in drawer   " + c.expected }
        Label { visible: c.counted !== ""; font.pixelSize: 22; text: c.countedLabel + "   " + c.counted }
        Label { visible: c.difference !== ""; font.pixelSize: 22; text: "Difference   " + c.difference }
        Label { visible: c.stale; width: 540; wrapMode: Text.WordWrap; font.pixelSize: 20; font.bold: true; color: "#a3261b"; text: "The drawer changed after this count. Count again." }
        Label { visible: c.parkedCount > 0; width: 540; wrapMode: Text.WordWrap; font.pixelSize: 20; font.bold: true; color: "#a3261b"; text: (c.parkedCount === 1 ? "1 parked basket is still open." : c.parkedCount + " parked baskets are still open.") + " Resume or discard before finishing the day." }
    }
    Column {
        x: 40
        y: 560
        spacing: 8
        Label { font.pixelSize: 18; color: "#4a545e"; text: "Cash drawer actions" }
        Row {
            spacing: 8
            Btn { width: 174; height: 64; text: "No-Sale"; onTapped: app.openDrawer("no_sale") }
            Btn { width: 174; height: 64; text: "Cash Drop"; onTapped: app.openDrawer("cash_drop") }
            Btn { width: 174; height: 64; text: "Float Top-Up"; onTapped: app.openDrawer("float_top_up") }
        }
        Label { width: 540; wrapMode: Text.WordWrap; color: "#1f3b57"; font.bold: true; text: v.message }
    }
    Label { x: 620; y: 100; text: "Type the counted cash" }
    Label { x: 620; y: 128; font.pixelSize: 48; text: "$" + (v.entry || "0") }
    Keypad { x: 620; y: 200 }
    Btn { x: 620; y: 536; width: 328; height: 72; primary: true; text: "Save count"; enabled: c.canSave; onTapped: app.saveCount() }
    Btn { x: 620; y: 616; width: 328; height: 64; text: "Finish day"; enabled: false }
}
