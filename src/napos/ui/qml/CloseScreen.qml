import QtQuick

Item {
    property var v: app.view
    property var c: v.close
    Header { title: "ADMIN  \u00b7  Close day"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }

    Column {
        x: 24
        y: 64
        width: 560
        spacing: 6

        Label { font.pixelSize: 18; font.bold: true; color: "#4a545e"; text: "Sales by payment method" }
        Label { visible: !c.salesByMethod || c.salesByMethod.length === 0; font.pixelSize: 17; color: "#5b6670"; text: "No sales recorded today." }
        Repeater {
            model: c.salesByMethod || []
            Item {
                width: 560
                height: 22
                Label { font.pixelSize: 18; text: modelData.method }
                Label { x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: 18; text: modelData.amount }
            }
        }
        Item {
            width: 560
            height: 24
            Label { font.pixelSize: 18; font.bold: true; text: "Total sales" }
            Label { x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: 18; font.bold: true; text: c.totalSales }
        }
        Item {
            width: 560
            height: 24
            Label { font.pixelSize: 18; font.bold: true; text: "Total refunds" }
            Label { x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: 18; font.bold: true; text: c.totalRefunds }
        }

        Rectangle { width: 560; height: 1; color: "#c3cad1" }

        Label { font.pixelSize: 18; font.bold: true; color: "#4a545e"; text: "Cash drawer" }
        Repeater {
            model: [["Opening float", c.float], ["Cash sales", c.sales], ["Float top-ups", c.topUps], ["Cash refunds", c.refunds], ["Cash payouts", c.payouts], ["Cash drops", c.drops]]
            Item {
                width: 560
                height: 22
                Label { font.pixelSize: 18; text: modelData[0] }
                Label { x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: 18; text: modelData[1] }
            }
        }
        Label { font.pixelSize: 26; font.bold: true; text: "Expected in drawer   " + c.expected }
        Label { visible: c.counted !== ""; font.pixelSize: 20; text: c.countedLabel + "   " + c.counted }
        Label { visible: c.difference !== ""; font.pixelSize: 20; text: "Difference   " + c.difference }
        Label {
            visible: c.stale
            width: 560
            wrapMode: Text.WordWrap
            font.pixelSize: 18
            font.bold: true
            color: "#a3261b"
            text: "The drawer changed after this count. Count again."
        }
        Label {
            visible: c.parkedCount > 0
            width: 560
            wrapMode: Text.WordWrap
            font.pixelSize: 18
            font.bold: true
            color: "#a3261b"
            text: (c.parkedCount === 1 ? "1 parked basket is still open." : c.parkedCount + " parked baskets are still open.") + " Resume or discard before finishing the day."
        }
    }

    Column {
        x: 24
        y: 632
        spacing: 6
        Label { font.pixelSize: 16; color: "#4a545e"; text: "Cash drawer actions" }
        Row {
            spacing: 8
            Btn { width: 181; height: 56; text: "No-Sale"; onTapped: app.openDrawer("no_sale") }
            Btn { width: 181; height: 56; text: "Cash Drop"; onTapped: app.openDrawer("cash_drop") }
            Btn { width: 182; height: 56; text: "Float Top-Up"; onTapped: app.openDrawer("float_top_up") }
        }
        Label { width: 560; wrapMode: Text.WordWrap; font.pixelSize: 16; color: "#1f3b57"; font.bold: true; text: v.message }
    }

    Label { x: 620; y: 68; text: "Type the counted cash" }
    Label { x: 620; y: 96; font.pixelSize: 44; text: "$" + (v.entry || "0") }
    Keypad { x: 620; y: 156; keyHeight: 64 }
    Btn { x: 620; y: 452; width: 328; height: 64; primary: !c.canFinish; text: "Save count"; enabled: c.canSave; onTapped: app.saveCount() }
    Btn { x: 620; y: 528; width: 328; height: 64; primary: !!c.canFinish; text: "Finish day"; enabled: !!c.canFinish; onTapped: app.finishDay() }
    Label {
        x: 620
        y: 604
        width: 368
        wrapMode: Text.WordWrap
        font.pixelSize: 18
        font.bold: true
        color: "#a3261b"
        visible: !c.canFinish && !!c.finishReason
        text: c.finishReason || ""
    }
}
