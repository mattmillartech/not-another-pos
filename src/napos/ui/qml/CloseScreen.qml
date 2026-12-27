import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var c: screen.v.close
    Header { app: screen.app; title: "ADMIN  \u00b7  Close day"; admin: true }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }

    Column {
        x: 24
        y: 64
        width: 560
        spacing: 6

        Label { font.pixelSize: 16; color: "#4a545e"; text: screen.c.since || "" }
        Repeater {
            model: [{ "method": "", "sales": "Sales", "refunds": "Refunds" }].concat(screen.c.byMethod || [], [{ "method": "Total", "sales": screen.c.totalSales, "refunds": screen.c.totalRefunds }])
            Item {
                id: methodRow
                required property var modelData
                property bool strong: methodRow.modelData.method === "" || methodRow.modelData.method === "Total"
                width: 560
                height: 22
                Label { width: 250; font.pixelSize: 18; font.bold: methodRow.strong; text: methodRow.modelData.method }
                Label { x: 260; width: 140; horizontalAlignment: Text.AlignRight; font.pixelSize: 18; font.bold: methodRow.strong; text: methodRow.modelData.sales || "" }
                Label { x: 420; width: 140; horizontalAlignment: Text.AlignRight; font.pixelSize: 18; font.bold: methodRow.strong; text: methodRow.modelData.refunds || "" }
            }
        }

        Rectangle { width: 560; height: 1; color: "#c3cad1" }

        Label { font.pixelSize: 18; font.bold: true; color: "#4a545e"; text: "Cash drawer" }
        Repeater {
            model: [["Opening float", screen.c.float], ["Cash sales", screen.c.sales], ["Float top-ups", screen.c.topUps], ["Cash refunds", screen.c.refunds], ["Cash payouts", screen.c.payouts], ["Cash drops", screen.c.drops]]
            Item {
                id: line
                required property var modelData
                width: 560
                height: 22
                Label { font.pixelSize: 18; text: line.modelData[0] }
                Label { x: 360; width: 200; horizontalAlignment: Text.AlignRight; font.pixelSize: 18; text: line.modelData[1] || "" }
            }
        }
        Label { font.pixelSize: 26; font.bold: true; text: "Expected in drawer   " + (screen.c.expected || "") }
        Label { visible: !!screen.c.counted; font.pixelSize: 20; text: screen.c.countedLabel + "   " + screen.c.counted }
        Label { visible: !!screen.c.difference; font.pixelSize: 20; text: "Difference   " + screen.c.difference }
        Label {
            id: staleWarning
            visible: !!screen.c.stale
            width: 560
            wrapMode: Text.WordWrap
            font.pixelSize: 18
            font.bold: true
            color: "#a3261b"
            text: "The drawer changed after this count. Count again."
        }
        Label {
            visible: screen.c.parkedCount > 0
            width: 560
            wrapMode: Text.WordWrap
            font.pixelSize: 18
            font.bold: true
            color: "#a3261b"
            text: (screen.c.parkedCount === 1 ? "1 parked basket is still open." : screen.c.parkedCount + " parked baskets are still open.") + " Resume or discard first, or finish the day and leave " + (screen.c.parkedCount === 1 ? "it" : "them") + " held."
        }
    }

    Column {
        x: 24
        y: 632
        spacing: 6
        Label { font.pixelSize: 16; color: "#4a545e"; text: "Cash drawer actions" }
        Row {
            spacing: 8
            Btn { width: 181; height: 56; text: "No-Sale"; onTapped: screen.app.openDrawer("no_sale") }
            Btn { width: 181; height: 56; text: "Cash Drop"; onTapped: screen.app.openDrawer("cash_drop") }
            Btn { width: 182; height: 56; text: "Float Top-Up"; onTapped: screen.app.openDrawer("float_top_up") }
        }
        // Finishing a stale count answers with the warning that already stands above.
        Label { width: 560; wrapMode: Text.WordWrap; font.pixelSize: 16; color: "#1f3b57"; font.bold: true; visible: !(screen.c.stale && screen.v.message.endsWith(staleWarning.text)); text: screen.v.message }
    }

    Label { x: 620; y: 68; text: "Type the counted cash" }
    Label { x: 620; y: 96; font.pixelSize: 44; text: "$" + (screen.v.entry || "0") }
    Keypad { app: screen.app; x: 620; y: 156; keyHeight: 64 }
    Btn { x: 620; y: 452; width: 328; height: 64; primary: !screen.c.canFinish; text: "Save count"; enabled: !!screen.c.canSave; onTapped: screen.app.saveCount() }
    Btn { x: 620; y: 528; width: 328; height: 64; primary: !!screen.c.canFinish; text: "Finish day"; enabled: !!screen.c.canFinish; onTapped: screen.app.finishDay() }
    Label {
        x: 620
        y: 604
        width: 368
        wrapMode: Text.WordWrap
        font.pixelSize: 18
        font.bold: true
        color: "#a3261b"
        visible: !screen.c.canFinish && !!screen.c.finishReason && screen.c.finishReason !== staleWarning.text
        text: screen.c.finishReason || ""
    }
}
