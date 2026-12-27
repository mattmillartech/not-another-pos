import QtQuick

Item {
    property var v: app.view
    property var c: v.close
    Header { title: "ADMIN  \u00b7  Close day"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }
    Column {
        x: 40
        y: 100
        spacing: 16
        Label { font.pixelSize: 24; text: "Opening float   " + c.float }
        Label { font.pixelSize: 24; text: "Cash sales   " + c.sales }
        Label { font.pixelSize: 24; text: "Cash payouts   " + c.payouts }
        Label { font.pixelSize: 32; font.bold: true; text: "Expected in drawer   " + c.expected }
        Label { visible: c.counted !== ""; font.pixelSize: 24; text: c.countedLabel + "   " + c.counted }
        Label { visible: c.difference !== ""; font.pixelSize: 24; text: "Difference   " + c.difference }
        Label { visible: c.stale; width: 540; wrapMode: Text.WordWrap; font.pixelSize: 24; font.bold: true; color: "#a3261b"; text: "The drawer changed after this count. Count again." }
        Label { visible: c.parkedCount > 0; width: 540; wrapMode: Text.WordWrap; font.pixelSize: 24; font.bold: true; color: "#a3261b"; text: (c.parkedCount === 1 ? "1 parked basket is still open." : c.parkedCount + " parked baskets are still open.") + " Resume or discard before finishing the day." }
    }
    Label { x: 620; y: 100; text: "Type the counted cash" }
    Label { x: 620; y: 128; font.pixelSize: 48; text: "$" + (v.entry || "0") }
    Keypad { x: 620; y: 200 }
    Btn { x: 620; y: 536; width: 328; height: 72; primary: true; text: "Save count"; enabled: c.canSave; onTapped: app.saveCount() }
    Btn { x: 620; y: 616; width: 328; height: 64; text: "Finish day"; enabled: false }
}
