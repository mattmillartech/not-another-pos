pragma ComponentBehavior: Bound
import QtQuick

// Who is paid and how much, with what is entered so far on the right.
Item {
    required property Controller app
    id: screen
    property var st: screen.app.status
    property var p: screen.app.payouts.view
    property string mode: p.mode || ""
    property var stock: p.stock || ({})

    // ----- who -----
    Item {
        visible: screen.mode === "payee"
        Row {
            x: 8; y: 128; spacing: 8
            Repeater {
                model: screen.p.kinds || []
                Btn { required property var modelData; width: screen.p.kindPages > 1 ? 114 : 144; selected: modelData.on; text: modelData.name; onTapped: screen.app.payouts.payoutKind(modelData.id) }
            }
            Btn { width: 48; visible: screen.p.kindPages > 1; text: "<"; enabled: screen.p.kindPage > 0; onTapped: screen.app.payouts.payoutTurn("kinds", -1) }
            Btn { width: 48; visible: screen.p.kindPages > 1; text: ">"; enabled: screen.p.kindPage + 1 < screen.p.kindPages; onTapped: screen.app.payouts.payoutTurn("kinds", 1) }
        }
        Grid {
            x: 8; y: 200; columns: 2; spacing: 8
            Repeater {
                model: screen.p.payees || []
                Btn { required property var modelData; width: 296; height: 72; size: 20; selected: modelData.on; text: modelData.name; onTapped: screen.app.payouts.payoutPayee(modelData.id) }
            }
        }
        Label {
            x: 16; y: 216; width: 580; wrapMode: Text.WordWrap
            visible: screen.mode === "payee" && (screen.p.payees || []).length === 0
            text: screen.p.canAdd ? "Nobody of this kind yet." : "First add a kind of payee, such as pickers or suppliers, under Kinds. Then add who is paid."
        }
        Btn { x: 8; y: 624; width: 296; height: 64; visible: !screen.p.clerkPayouts; text: screen.p.canAdd ? "Add a payee" : "Set up kinds"; onTapped: screen.p.canAdd ? screen.app.payouts.payoutAdd() : screen.app.payouts.payoutTab("kinds") }
        Pager {
            x: 8; y: 696; barHeight: 64
            page: screen.p.payeePage || 0
            pages: screen.p.payeePages || 1
            onTurned: function(delta) { screen.app.payouts.payoutTurn("payees", delta) }
        }
    }

    // ----- how much -----
    Item {
        visible: screen.mode === "amount"
        Column {
            x: 8; y: 128; spacing: 8
            Repeater {
                model: screen.p.rates || []
                Btn { required property var modelData; width: 248; height: 72; selected: modelData.on; text: modelData.name; onTapped: screen.app.payouts.payoutRate(modelData.id) }
            }
            Btn { width: 248; height: 72; selected: !!screen.p.byHand; text: "Type an amount"; onTapped: screen.app.payouts.payoutRate(0) }
            Row {
                spacing: 8
                visible: screen.p.ratePages > 1
                Btn { width: 120; text: "Previous"; enabled: screen.p.ratePage > 0; onTapped: screen.app.payouts.payoutTurn("rates", -1) }
                Btn { width: 120; text: "Next"; enabled: screen.p.ratePage + 1 < screen.p.ratePages; onTapped: screen.app.payouts.payoutTurn("rates", 1) }
            }
        }
        Label { x: 272; y: 128; width: 336; text: screen.p.asks || "Pick a rate, or type an amount" }
        Label { x: 272; y: 156; width: 336; visible: !!screen.p.chosen; font.pixelSize: Theme.fontDisplaySm; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 18; text: screen.p.shown || "" }
        Keypad { app: screen.app; x: 272; y: 216; visible: !!screen.p.chosen; bottomLeftKey: screen.p.timeKey ? ":" : "."; allowDecimal: screen.p.byHand ? !!(screen.app.currency && screen.app.currency.allowDecimal) : true }
        Rectangle {
            objectName: "payoutTimeFeedback"
            x: 272; y: 540; width: 336
            height: Math.max(44, payoutFeedbackLabel.implicitHeight + 20)
            radius: Theme.radiusMd
            visible: !!screen.p.chosen && !!(screen.st.message || screen.p.timeHint)
            color: screen.st.message ? Theme.dangerSurface : Theme.warningSurface
            border.color: screen.st.message ? Theme.dangerBorder : Theme.warningBorder
            border.width: 1
            Label {
                id: payoutFeedbackLabel
                objectName: "payoutTimeFeedbackText"
                anchors.left: parent.left
                anchors.right: parent.right
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: 12
                anchors.rightMargin: 12
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontBodySm
                font.bold: !!screen.st.message
                color: screen.st.message ? Theme.danger : Theme.warningText
                text: screen.st.message || screen.p.timeHint || ""
            }
        }
    }

    // ----- the stock that came with it -----
    Item {
        visible: screen.mode === "stock" && !screen.stock.counting
        Row {
            x: 8; y: 128; spacing: 8
            Btn { width: 296; selected: !!screen.stock.now; text: "Receive now"; onTapped: screen.app.payouts.payoutStockBy("now") }
            Btn { width: 296; selected: !screen.stock.now; text: "Link receipt (already received)"; onTapped: screen.app.payouts.payoutStockBy("before") }
        }
        Column {
            x: 8; y: 192; spacing: 5
            Repeater {
                model: screen.stock.rows || []
                Btn { required property var modelData; width: 600; height: 56; selected: modelData.on; text: modelData.name + (modelData.detail ? "   " + modelData.detail : ""); onTapped: screen.app.payouts.payoutStockPick(modelData.id) }
            }
        }
        Label {
            x: 16; y: 208; width: 580; wrapMode: Text.WordWrap
            visible: screen.mode === "stock" && (screen.stock.rows || []).length === 0
            text: screen.stock.now ? "No product has Count stock on." : "Everything received is already linked to a payout."
        }
        Btn { x: 8; y: 624; width: 600; height: 64; primary: true; text: "Stock is right"; onTapped: screen.app.payouts.payoutStockDone() }
        Pager {
            x: 8; y: 696; barHeight: 64
            page: screen.stock.page || 0
            pages: screen.stock.pages || 1
            onTurned: function(delta) { screen.app.payouts.payoutTurn("stock", delta) }
        }
    }
    Item {
        visible: screen.mode === "stock" && !!screen.stock.counting
        Label { x: 16; y: 136; width: 580; font.pixelSize: Theme.fontHeading; font.bold: true; text: "How much came: " + (screen.stock.counting || "") }
        Label { x: 16; y: 172; font.pixelSize: Theme.fontDisplayMd; text: (screen.p.entry || "0") + (screen.stock.unit ? " " + screen.stock.unit : "") }
        Keypad { app: screen.app; x: 16; y: 232 }
        Btn { x: 16; y: 568; width: 160; height: 72; text: "Cancel"; onTapped: screen.app.payouts.payoutStockPick("") }
        Btn { x: 184; y: 568; width: 160; height: 72; primary: true; text: "Set"; enabled: (screen.p.entry || "") !== ""; onTapped: screen.app.payouts.payoutStockSet() }
    }

    // ----- so far -----
    Column {
        x: 624; y: 128; spacing: 8
        Btn { width: 392; height: 72; size: 22; text: screen.p.payee ? screen.p.payee + "  (" + screen.p.kind + ")" : "Pick who is paid"; enabled: !!screen.p.payee; onTapped: screen.app.payouts.payoutChangePayee() }
        Label { width: 392; height: 24; text: screen.p.sum || "" }
        Label { font.pixelSize: Theme.fontDisplayLg; font.bold: true; text: screen.p.paid || (screen.app.currency && screen.app.currency.zero) || "" }
        Label { width: 392; height: 24; color: Theme.textMuted; text: screen.p.exact || "" }
        Label { text: "Paid from" }
        Row {
            spacing: 8
            Btn { width: 192; selected: !!screen.p.cash; text: "Cash drawer"; onTapped: screen.app.payouts.payoutFrom("cash") }
            Btn { width: 192; selected: !screen.p.cash; text: "Other"; onTapped: screen.app.payouts.payoutFrom("other") }
        }
        Btn { width: 392; text: screen.p.note ? "Note: " + screen.p.note : "Add a note"; onTapped: screen.app.payouts.payoutNote() }
        Btn { width: 392; visible: !!screen.p.bringsStock; selected: screen.mode === "stock"; text: screen.p.stockText || ""; onTapped: screen.mode === "stock" ? screen.app.payouts.payoutStockDone() : screen.app.payouts.payoutStock() }
    }
    Label {
        x: 624; y: 600; width: 392; height: 80
        verticalAlignment: Text.AlignBottom
        wrapMode: Text.WordWrap
        readonly property string sideMessage: screen.mode === "amount" && screen.p.chosen ? "" : (screen.st.message || "")
        color: sideMessage ? Theme.danger : Theme.textMuted
        font.bold: !!sideMessage
        text: sideMessage || screen.p.problem || ""
    }
    Btn { x: 624; y: 688; width: 392; height: 72; primary: true; size: 22; text: "Review"; enabled: !!screen.p.ready; onTapped: screen.app.payouts.payoutReview() }
}
