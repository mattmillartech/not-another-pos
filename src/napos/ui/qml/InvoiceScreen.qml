import QtQuick

// Invoices still owed and those that are paid. One tapped shows in full, and can be marked as paid.
Item {
    required property var app
    id: screen
    property var v: screen.app.view
    property var i: v.invoices
    property string mode: i.mode || ""
    property var one: i.one || ({})
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Invoices"
        backText: screen.mode === "done" ? "" : screen.mode === "pay" || screen.mode === "undo" ? "Invoices" : "Admin"
        onBack: screen.mode === "pay" || screen.mode === "undo" ? screen.app.invoiceCancel() : screen.app.go("admin_home")
    }

    // ----- the lists -----
    Item {
        visible: screen.mode === "list"
        Row {
            x: 8; y: 64; spacing: 8
            Repeater {
                model: screen.i.tabs || []
                Btn { width: 296; height: 48; selected: screen.i.owed === (index === 0); text: modelData; onTapped: screen.app.invoicesShow(index === 0) }
            }
        }
        Row {
            x: 8; y: 120; spacing: 8
            Repeater {
                model: [["all", "All", 64], ["today", "Today", 84], ["yesterday", "Yesterday", 116], ["week", "7 days", 84]]
                Btn {
                    width: modelData[2]; height: 48; size: 16
                    selected: (screen.i.datePreset || "all") === modelData[0]
                    text: modelData[1]
                    onTapped: screen.app.invoicesDatePreset(modelData[0])
                }
            }
            Btn {
                width: 140; height: 48; size: 16
                selected: !!(screen.i.query)
                text: screen.i.query ? screen.i.query : "Search"
                onTapped: screen.app.invoicesSearch()
            }
            Btn {
                width: 72; height: 48; size: 16
                enabled: !!(screen.i.filtered)
                text: "Reset"
                onTapped: screen.app.invoicesResetFilters()
            }
        }
        Label { x: 624; y: 64; width: 392; height: 48; verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontTitle; font.bold: true; text: "Owed in all   " + (screen.i.totalOwed || "") }
        Label {
            x: 16; y: 184
            visible: (screen.i.rows || []).length === 0
            text: screen.i.filtered ? "No matching invoices." : (screen.i.owed ? "Nobody owes anything on an invoice." : "No invoice has been paid yet.")
        }
        Column {
            x: 8; y: 176; spacing: 5
            Repeater {
                model: screen.i.rows || []
                ListRow {
                    width: 600; height: 60
                    selected: !!modelData.on
                    onTapped: screen.app.invoiceLook(modelData.on ? 0 : modelData.id)
                    Label { id: who; x: 12; y: lineCount > 1 ? 2 : 7; width: 430; wrapMode: Text.Wrap; maximumLineCount: 2; lineHeight: 0.9; font.bold: true; text: modelData.customer }
                    Label { x: 12; y: who.lineCount > 1 ? 40 : 34; width: 430; font.pixelSize: who.lineCount > 1 ? Theme.fontSm : Theme.fontMd; color: Theme.textMuted; text: modelData.detail }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 7; font.pixelSize: Theme.fontLg; font.bold: true; text: modelData.amount }
                    Label { anchors.right: parent.right; anchors.rightMargin: 12; y: 34; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: modelData.state }
                }
            }
        }
        Pager {
            x: 8; y: 696; barHeight: 64
            prevText: "Newer"
            nextText: "Older"
            page: screen.i.page || 0
            pages: screen.i.pages || 1
            onTurned: function(delta) { screen.app.invoicesTurn(delta) }
        }
    }

    // ----- one invoice -----
    Column {
        x: screen.mode === "list" ? 624 : 24
        y: screen.mode === "list" ? 140 : 80
        width: screen.mode === "list" ? 392 : 560
        spacing: 8
        visible: !!screen.one.title && screen.mode !== "done"
        Label { width: parent.width; wrapMode: Text.Wrap; maximumLineCount: 2; font.pixelSize: Theme.fontHeading; font.bold: true; text: screen.one.title || "" }
        Label { width: parent.width; font.pixelSize: Theme.fontDisplayMd; fontSizeMode: Text.HorizontalFit; minimumPixelSize: 18; font.bold: true; text: (screen.one.amount || "") + "  " + (screen.one.label || "") }
        Repeater {
            model: screen.one.rows || []
            Item {
                width: parent.width
                height: said.height
                Label { width: 132; color: Theme.textMuted; text: modelData.label }
                Label { id: said; x: 136; width: parent.width - 136; wrapMode: Text.WordWrap; maximumLineCount: 3; text: modelData.text }
            }
        }
        Label { width: parent.width; visible: !!screen.one.stands; wrapMode: Text.WordWrap; color: Theme.textMuted; text: screen.one.stands || "" }
    }
    Row {
        x: 624; y: 552; spacing: 8
        visible: screen.mode === "list" && !!(screen.i.canViewReceipt)
        Btn {
            width: screen.i.canReprint ? 192 : 392; height: 56
            text: "View receipt"
            onTapped: screen.app.invoiceViewReceipt()
        }
        Btn {
            visible: !!(screen.i.canReprint)
            width: 192; height: 56
            enabled: !screen.i.printing
            text: screen.i.printing ? "Printing" : "Reprint receipt"
            onTapped: screen.app.invoiceReprint()
        }
    }
    Btn { x: 624; y: 616; width: 392; height: 64; visible: screen.mode === "list" && !!screen.one.canUndo; danger: true; text: "This was not paid"; onTapped: screen.app.invoiceUndo() }
    Btn { x: 624; y: 616; width: 392; height: 64; visible: screen.mode === "list" && !!screen.one.canPay; primary: true; size: 22; text: "Mark as paid"; onTapped: screen.app.invoicePay() }
    Label {
        x: 624; y: 688; width: 392; visible: screen.mode === "list"; wrapMode: Text.WordWrap; font.bold: true
        color: (!screen.i.printerAlert && !screen.v.message && !!screen.i.reprintStatus) ? Theme.successText : Theme.danger
        text: screen.i.printerAlert || screen.v.message || screen.i.reprintStatus || ""
    }

    // ----- how it was paid -----
    Column {
        x: 624; y: 80; spacing: 8
        visible: screen.mode === "pay"
        Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: "How was it paid?" }
        Grid {
            columns: 2; spacing: 8
            Repeater {
                model: screen.i.ways || []
                Btn { width: 192; height: 72; size: 20; selected: modelData.on; text: modelData.name; onTapped: screen.app.invoiceWay(modelData.name) }
            }
        }
        Btn { width: 392; selected: !!screen.i.note; text: screen.i.note ? "Note: " + screen.i.note : "Add a note, such as a cheque number"; onTapped: screen.app.invoicePaymentNote() }
        Label { width: 392; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontHeading; font.bold: true; text: screen.i.take || "" }
        Label { width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "It is marked as paid in full, today. Only cash goes into the drawer." }
    }

    // ----- why it was not -----
    Column {
        x: 624; y: 80; spacing: 8
        visible: screen.mode === "undo"
        Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: "Why was it not paid?" }
        Repeater {
            model: screen.i.reasons || []
            Btn { width: 392; selected: screen.i.reason === modelData; text: modelData; onTapped: screen.app.invoiceReason(modelData) }
        }
        Btn {
            property bool typed: !!screen.i.reason && screen.i.reasons.indexOf(screen.i.reason) < 0
            width: 392; selected: typed
            text: typed ? screen.i.reason : "Type another reason"
            onTapped: screen.app.invoiceTypeReason()
        }
        Label { width: 392; wrapMode: Text.WordWrap; text: "The payment stays on record, with an entry that undoes it, and the invoice is owed again." }
    }
    Label { x: 24; y: 624; width: 976; visible: screen.mode === "pay" || screen.mode === "undo"; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.v.message }
    // Not where Mark as paid was, so a double tap records nothing.
    Btn { x: 8; y: 688; width: 440; height: 72; visible: screen.mode === "pay" || screen.mode === "undo"; primary: screen.mode === "pay"; danger: screen.mode === "undo"; size: 22; enabled: !!screen.i.ready; text: screen.mode === "undo" ? (screen.i.ready ? "It is still owed" : "Choose a reason") : (screen.i.ready ? "Paid by " + screen.i.way.toLowerCase().replace("another way", "other means") : "Choose how"); onTapped: screen.app.invoiceConfirm() }
    Btn { x: 456; y: 688; width: 160; height: 72; visible: screen.mode === "pay" || screen.mode === "undo"; text: "Cancel"; onTapped: screen.app.invoiceCancel() }

    // ----- recorded -----
    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 160; spacing: 20
        visible: screen.mode === "done"
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontDisplaySm; font.bold: true; text: screen.i.done && screen.i.done.title || "" }
        Label { width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; maximumLineCount: 2; font.pixelSize: Theme.fontHeading; text: screen.i.done && screen.i.done.customer || "" }
        Label { width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontH2; font.bold: true; text: screen.i.done && screen.i.done["do"] || "" }
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontLg; text: screen.i.done && screen.i.done.drawer || "" }
        Label { width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.v.message }
    }
    Btn { x: 348; y: 560; width: 328; height: 72; visible: screen.mode === "done"; primary: true; size: 22; text: "Done"; onTapped: screen.app.invoiceDone() }
}
