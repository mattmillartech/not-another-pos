import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var c: screen.v.close
    Header { app: screen.app; title: "ADMIN  \u00b7  Close day"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }
    Column {
        x: 40
        y: 72
        spacing: 8
        Repeater {
            model: [["Opening float", screen.c.float], ["Cash sales", screen.c.sales], ["Float top-ups", screen.c.topUps], ["Cash refunds", screen.c.refunds], ["Cash payouts", screen.c.payouts], ["Cash drops", screen.c.drops]]
            Item {
                id: line
                required property var modelData
                width: 540
                height: 26
                Label { font.pixelSize: 20; text: line.modelData[0] }
                Label { x: 340; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: 20; text: line.modelData[1] }
            }
        }
        Label { font.pixelSize: 30; font.bold: true; text: "Expected in drawer   " + screen.c.expected }
        Label { visible: screen.c.counted !== ""; font.pixelSize: 22; text: screen.c.countedLabel + "   " + screen.c.counted }
        Label { visible: screen.c.difference !== ""; font.pixelSize: 22; text: "Difference   " + screen.c.difference }
        Label { visible: screen.c.stale; width: 540; wrapMode: Text.WordWrap; font.pixelSize: 20; font.bold: true; color: "#a3261b"; text: "The drawer changed after this count. Count again." }
        Label { visible: screen.c.parkedCount > 0; width: 540; wrapMode: Text.WordWrap; font.pixelSize: 20; font.bold: true; color: "#a3261b"; text: (screen.c.parkedCount === 1 ? "1 parked basket is still open." : screen.c.parkedCount + " parked baskets are still open.") + " Resume or discard before finishing the day." }
    }
    Column {
        x: 40
        y: 560
        spacing: 8
        Label { font.pixelSize: 18; color: "#4a545e"; text: "Cash drawer actions" }
        Row {
            spacing: 8
            Btn { width: 174; height: 64; text: "No-Sale"; onTapped: screen.app.openDrawer("no_sale") }
            Btn { width: 174; height: 64; text: "Cash Drop"; onTapped: screen.app.openDrawer("cash_drop") }
            Btn { width: 174; height: 64; text: "Float Top-Up"; onTapped: screen.app.openDrawer("float_top_up") }
        }
        Label { width: 540; wrapMode: Text.WordWrap; color: "#1f3b57"; font.bold: true; text: screen.v.message }
    }
    Label { x: 620; y: 100; text: "Type the counted cash" }
    Label { x: 620; y: 128; font.pixelSize: 48; text: "$" + (screen.v.entry || "0") }
    Keypad { app: screen.app; x: 620; y: 200 }
    Btn { x: 620; y: 536; width: 328; height: 72; primary: true; text: "Save count"; enabled: screen.c.canSave; onTapped: screen.app.saveCount() }
    Btn { x: 620; y: 616; width: 328; height: 64; text: "Finish day"; enabled: false }
}
