import QtQuick

// The payouts of a day, week or month, with what each payee got in it. A payout tapped shows in full.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var p: v.payouts
    property bool reversing: p.mode === "reverse"
    property var one: p.looking || ({})
    property bool looking: !!one.title

    Item {
        visible: !screen.reversing
        Row {
            x: 8; y: 174; spacing: 8
            Repeater {
                model: [["day", "Day"], ["week", "Week"], ["month", "Month"]]
                Btn { width: 80; height: 48; selected: screen.p.unit === modelData[0]; text: modelData[1]; onTapped: screen.app.payoutsBy(modelData[0]) }
            }
            Btn { width: 56; height: 48; size: 24; text: "<"; onTapped: screen.app.payoutsBack(1) }
            Label { width: 208; height: 48; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; font.pixelSize: 16; text: screen.p.period || "" }
            Btn { width: 56; height: 48; size: 24; text: ">"; enabled: !screen.p.atLatest; onTapped: screen.app.payoutsBack(-1) }
        }
        Row {
            x: 8; y: 228; spacing: 8
            Btn {
                width: 176; height: 48; size: 16
                selected: !!(screen.p.payeeFilter)
                text: screen.p.payeeFilter ? screen.p.payeeFilter : "All payees"
                onTapped: screen.app.payoutFilterPayee()
            }
            Btn {
                width: 156; height: 48; size: 16
                selected: !!(screen.p.kindFilter)
                text: screen.p.kindFilter ? screen.p.kindFilter : "All kinds"
                onTapped: screen.app.payoutFilterKind()
            }
            Btn {
                width: 148; height: 48; size: 16
                selected: !!(screen.p.sourceFilter)
                text: screen.p.sourceFilterLabel || "All sources"
                onTapped: screen.app.payoutFilterSource()
            }
            Btn {
                width: 96; height: 48; size: 16
                enabled: !!(screen.p.filtered)
                text: "Reset"
                onTapped: screen.app.payoutResetFilters()
            }
        }
        Label { x: 16; y: 290; visible: (screen.p.rows || []).length === 0; text: screen.p.filtered ? "No matching payouts." : "No payouts then." }
        Column {
            x: 8; y: 282; spacing: 5
            Repeater {
                model: screen.p.rows || []
                Rectangle {
                    width: 600; height: 53; radius: 8
                    color: modelData.on ? "#dce6ef" : "white"
                    border.color: modelData.on ? "#1f3b57" : "#8b949e"
                    Label { x: 12; y: 4; width: 392; elide: Text.ElideRight; font.bold: true; text: modelData.payee + (modelData.state ? "  (" + modelData.state + ")" : "") }
                    Label { x: 12; y: 28; width: 392; elide: Text.ElideRight; font.pixelSize: 15; color: "#4a545e"; text: modelData.when + "   " + modelData.what }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 4; font.pixelSize: 19; font.bold: true; text: modelData.paid }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 28; font.pixelSize: 15; color: "#4a545e"; text: modelData.source }
                    MouseArea { anchors.fill: parent; onClicked: screen.app.payoutLook(modelData.on ? 0 : modelData.id) }
                }
            }
        }
        Pager {
            x: 8; y: 696; barHeight: 60
            prevText: "Newer"
            nextText: "Older"
            page: screen.p.page || 0
            pages: screen.p.pages || 1
            onTurned: function(delta) { screen.app.payoutTurn("history", delta) }
        }
    }

    // ----- per payee -----
    Item {
        x: 624; y: 174
        visible: !screen.reversing && !screen.looking
        Label { width: 160; font.bold: true; text: "Per payee" }
        Label { x: 160; width: 112; horizontalAlignment: Text.AlignRight; font.bold: true; text: "Cash" }
        Label { x: 280; width: 112; horizontalAlignment: Text.AlignRight; font.bold: true; text: "Other" }
        Column {
            y: 28; spacing: 3
            Repeater {
                model: screen.p.totals || []
                Item {
                    width: 392; height: 38
                    Label { width: 392; elide: Text.ElideRight; font.pixelSize: 17; text: modelData.payee }
                    Label { y: 19; width: 156; height: 19; verticalAlignment: Text.AlignVCenter; font.pixelSize: 14; color: "#4a545e"; text: modelData.kind }
                    Label { x: 160; y: 18; width: 112; horizontalAlignment: Text.AlignRight; font.pixelSize: 16; text: modelData.cash }
                    Label { x: 280; y: 18; width: 112; horizontalAlignment: Text.AlignRight; font.pixelSize: 16; text: modelData.other }
                }
            }
        }
        Rectangle { y: 358; width: 392; height: 1; color: "#8b949e" }
        Label { y: 364; width: 160; font.bold: true; text: "All" }
        Label { x: 160; y: 364; width: 112; horizontalAlignment: Text.AlignRight; font.bold: true; text: screen.p.all ? screen.p.all.cash : "" }
        Label { x: 280; y: 364; width: 112; horizontalAlignment: Text.AlignRight; font.bold: true; text: screen.p.all ? screen.p.all.other : "" }
        Label { y: 390; width: 392; horizontalAlignment: Text.AlignRight; font.pixelSize: 22; font.bold: true; text: "Paid in all   " + (screen.p.all ? screen.p.all.paid : "") }
        Message { app: screen.app; y: 420; width: 392; maximumLineCount: 2 }
        Pager {
            y: 462; barHeight: 48; buttonWidth: 120; labelWidth: 136
            page: screen.p.totalPage || 0
            pages: screen.p.totalPages || 1
            onTurned: function(delta) { screen.app.payoutTurn("totals", delta) }
        }
        Btn { y: 522; width: 392; height: 60; primary: true; size: 20; text: "Export CSV"; onTapped: screen.app.payoutExport() }
    }

    // ----- one payout -----
    Column {
        x: screen.reversing ? 24 : 624
        y: screen.reversing ? 120 : 174
        width: screen.reversing ? 560 : 392
        spacing: 8
        visible: screen.looking
        Label { width: parent.width; font.pixelSize: 22; font.bold: true; text: screen.one.title || "" }
        Label { font.pixelSize: 40; font.bold: true; text: screen.one.paid || "" }
        Repeater {
            model: screen.one.rows || []
            Item {
                width: parent.width
                height: said.height
                Label { width: 132; color: "#4a545e"; text: modelData.label }
                Label { id: said; x: 136; width: parent.width - 136; wrapMode: Text.WordWrap; maximumLineCount: 2; text: modelData.text }
            }
        }
    }
    Btn { x: 624; y: 616; width: 392; height: 64; danger: true; visible: !screen.reversing && screen.looking && !!screen.one.canReverse; text: "Reverse this payout"; onTapped: screen.app.payoutReverse() }
    Btn { x: 624; y: 696; width: 392; height: 60; visible: !screen.reversing && screen.looking; text: "Back to the totals"; onTapped: screen.app.payoutLook(0) }

    // ----- undoing it -----
    Column {
        x: 624; y: 120; spacing: 8
        visible: screen.reversing
        Label { font.pixelSize: 22; font.bold: true; text: "Why is it reversed?" }
        Repeater {
            model: screen.p.reasons || []
            Btn { width: 392; selected: screen.p.reason === modelData; text: modelData; onTapped: screen.app.payoutReason(modelData) }
        }
        Btn {
            property bool typed: !!screen.p.reason && screen.p.reasons.indexOf(screen.p.reason) < 0
            width: 392; selected: typed
            text: typed ? screen.p.reason : "Type another reason"
            onTapped: screen.app.payoutTypeReason()
        }
        Label {
            width: 392; wrapMode: Text.WordWrap
            text: "The payout stays in the list, with an entry that undoes it. "
                + (screen.one.cash ? "Put the cash back in the drawer." : "Get the money back the way it was paid.")
                + (screen.one.stock ? " The stock it brought stays counted." : "")
        }
    }
    Label { x: 24; y: 600; width: 976; visible: screen.reversing; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: screen.v.message }
    Btn { x: 8; y: 688; width: 440; height: 72; visible: screen.reversing; danger: true; size: 22; text: screen.p.reason ? "Reverse " + (screen.one.paid || "") : "Choose a reason"; enabled: !!screen.p.reason; onTapped: screen.app.payoutConfirm() }
    Btn { x: 456; y: 688; width: 160; height: 72; visible: screen.reversing; text: "Keep it"; onTapped: screen.app.payoutKeep() }
}
