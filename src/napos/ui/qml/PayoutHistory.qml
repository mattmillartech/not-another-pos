pragma ComponentBehavior: Bound
import QtQuick

// The payouts of a day, week or month, with what each payee got in it. A payout tapped shows in full.
Item {
    required property Controller app
    id: screen
    property var st: screen.app.status
    property var p: screen.app.payouts.view
    property bool reversing: p.mode === "reverse"
    property var one: p.looking || ({})
    property bool looking: !!one.title

    Item {
        visible: !screen.reversing
        Row {
            x: 8; y: 128; spacing: 8
            Repeater {
                model: [["day", "Day"], ["week", "Week"], ["month", "Month"]]
                Btn { required property var modelData; width: 80; height: 48; selected: screen.p.unit === modelData[0]; text: modelData[1]; onTapped: screen.app.payouts.payoutsBy(modelData[0]) }
            }
            Btn { width: 56; height: 48; size: 24; text: "<"; onTapped: screen.app.payouts.payoutsBack(1) }
            Label { width: 208; height: 48; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontMd; text: screen.p.period || "" }
            Btn { width: 56; height: 48; size: 24; text: ">"; enabled: !screen.p.atLatest; onTapped: screen.app.payouts.payoutsBack(-1) }
        }
        Row {
            x: 8; y: 184; spacing: 8
            Btn {
                width: 176; height: 48; size: 16
                selected: !!(screen.p.payeeFilter)
                text: screen.p.payeeFilter ? screen.p.payeeFilter : "All payees"
                onTapped: screen.app.payouts.payoutFilterPayee()
            }
            Btn {
                width: 156; height: 48; size: 16
                selected: !!(screen.p.kindFilter)
                text: screen.p.kindFilter ? screen.p.kindFilter : "All kinds"
                onTapped: screen.app.payouts.payoutFilterKind()
            }
            Btn {
                width: 148; height: 48; size: 16
                selected: !!(screen.p.sourceFilter)
                text: screen.p.sourceFilterLabel || "All sources"
                onTapped: screen.app.payouts.payoutFilterSource()
            }
            Btn {
                width: 96; height: 48; size: 16
                enabled: !!(screen.p.filtered)
                text: "Reset"
                onTapped: screen.app.payouts.payoutResetFilters()
            }
        }
        Label { x: 16; y: 248; visible: (screen.p.rows || []).length === 0; text: screen.p.filtered ? "No matching payouts." : "No payouts then." }
        Column {
            x: 8; y: 240; spacing: 6
            Repeater {
                model: screen.p.rows || []
                ListRow {
                    id: delegateItem
                    required property var modelData
                    width: 600; height: 57
                    selected: !!modelData.on
                    accessibleName: (delegateItem.modelData.payee || "")
                        + (delegateItem.modelData.paid ? ", " + delegateItem.modelData.paid : "")
                        + (delegateItem.modelData.state ? ", " + delegateItem.modelData.state : "")
                    onTapped: screen.app.payouts.payoutLook(delegateItem.modelData.on ? 0 : delegateItem.modelData.id)
                    Label { x: 12; y: 6; width: 392; font.bold: true; text: delegateItem.modelData.payee + (delegateItem.modelData.state ? "  (" + delegateItem.modelData.state + ")" : "") }
                    Label { x: 12; y: 31; width: 392; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: delegateItem.modelData.when + "   " + delegateItem.modelData.what }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 6; font.pixelSize: Theme.fontLg; font.bold: true; text: delegateItem.modelData.paid }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 32; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: delegateItem.modelData.source }
                }
            }
        }
        Pager {
            x: 8; y: 696; barHeight: 64
            prevText: "Newer"
            nextText: "Older"
            page: screen.p.page || 0
            pages: screen.p.pages || 1
            onTurned: function(delta) { screen.app.payouts.payoutTurn("history", delta) }
        }
    }

    // ----- per payee -----
    Item {
        x: 624; y: 128
        visible: !screen.reversing && !screen.looking
        Label { width: 160; font.bold: true; text: "Per payee" }
        Label { x: 160; width: 112; horizontalAlignment: Text.AlignRight; font.bold: true; text: "Cash" }
        Label { x: 280; width: 112; horizontalAlignment: Text.AlignRight; font.bold: true; text: "Other" }
        Column {
            y: 32; spacing: 4
            Repeater {
                model: screen.p.totals || []
                Item {
                    id: delegateItem2
                    required property var modelData
                    width: 392; height: 42
                    Label { width: 392; text: delegateItem2.modelData.payee }
                    Label { y: 22; width: 156; height: 20; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: delegateItem2.modelData.kind }
                    Label { x: 160; y: 21; width: 112; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; text: delegateItem2.modelData.cash }
                    Label { x: 280; y: 21; width: 112; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontMd; text: delegateItem2.modelData.other }
                }
            }
        }
        Rectangle { y: 404; width: 392; height: 1; color: Theme.border }
        Label { y: 410; width: 160; font.bold: true; text: "All" }
        Label { x: 160; y: 410; width: 112; horizontalAlignment: Text.AlignRight; font.bold: true; text: screen.p.all ? screen.p.all.cash : "" }
        Label { x: 280; y: 410; width: 112; horizontalAlignment: Text.AlignRight; font.bold: true; text: screen.p.all ? screen.p.all.other : "" }
        Label { y: 436; width: 392; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontTitle; font.bold: true; text: "Paid in all   " + (screen.p.all ? screen.p.all.paid : "") }
        Message { app: screen.app; y: 468; width: 392; maximumLineCount: 2 }
        Pager {
            y: 508; barHeight: 52; buttonWidth: 120; labelWidth: 136
            page: screen.p.totalPage || 0
            pages: screen.p.totalPages || 1
            onTurned: function(delta) { screen.app.payouts.payoutTurn("totals", delta) }
        }
        Btn { y: 568; width: 392; height: 64; primary: true; size: 20; text: "Export CSV"; onTapped: screen.app.payouts.payoutExport() }
    }

    // ----- one payout -----
    Column {
        x: screen.reversing ? 24 : 624
        y: screen.reversing ? 80 : 128
        width: screen.reversing ? 560 : 392
        spacing: 8
        visible: screen.looking
        Label { width: parent.width; font.pixelSize: Theme.fontTitle; font.bold: true; text: screen.one.title || "" }
        Label { font.pixelSize: Theme.fontDisplayMd; font.bold: true; text: screen.one.paid || "" }
        Repeater {
            model: screen.one.rows || []
            Item {
                id: delegateItem3
                required property var modelData
                width: parent.width
                height: said.height
                Label { width: 132; color: Theme.textMuted; text: delegateItem3.modelData.label }
                Label { id: said; x: 136; width: parent.width - 136; wrapMode: Text.WordWrap; maximumLineCount: 2; text: delegateItem3.modelData.text }
            }
        }
    }
    Btn { x: 624; y: 616; width: 392; height: 64; danger: true; visible: !screen.reversing && screen.looking && !!screen.one.canReverse; text: "Reverse this payout"; onTapped: screen.app.payouts.payoutReverse() }

    // ----- undoing it -----
    Column {
        x: 624; y: 80; spacing: 8
        visible: screen.reversing
        Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: "Why is it reversed?" }
        ReasonPicker {
            reasons: screen.p.reasons
            reason: screen.p.reason || ""
            onReasonPicked: function(value) { screen.app.payouts.payoutReason(value) }
            onCustomTapped: screen.app.payouts.payoutTypeReason()
        }
        Label {
            width: 392; wrapMode: Text.WordWrap
            text: "The payout stays in the list, with an entry that undoes it. "
                + (screen.one.cash ? "Put the cash back in the drawer." : "Get the money back the way it was paid.")
                + (screen.one.stock ? " The stock it brought stays counted." : "")
        }
    }
    Label { x: 24; y: 600; width: 976; visible: screen.reversing; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.st.message }
    Btn { x: 8; y: 688; width: 440; height: 72; visible: screen.reversing; danger: true; size: 22; text: screen.p.reason ? "Reverse " + (screen.one.paid || "") : "Choose a reason"; enabled: !!screen.p.reason; onTapped: screen.app.payouts.payoutConfirm() }
    Btn { x: 456; y: 688; width: 160; height: 72; visible: screen.reversing; text: "Keep it"; onTapped: screen.app.payouts.payoutKeep() }
}
