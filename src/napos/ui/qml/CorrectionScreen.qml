pragma ComponentBehavior: Bound
import QtQuick

// Put right how a saved sale was paid. The sale keeps what was rung up; this adds a record beside it.
Item {
    required property Controller app
    id: screen
    property var c: screen.app.corrections.view
    property var st: screen.app.status
    property bool done: !!(c.done && c.done.title)
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: screen.c.title || ""
        backText: screen.done ? "" : "Sale " + screen.c.sale
        onBack: screen.app.corrections.correctionBack()
    }

    Item {
        visible: !screen.done
        Column {
            x: 8; y: 64
            id: paymentColumn
            property bool compact: (screen.c.pages || 1) > 1 || (screen.c.historyPages || 1) > 1
            spacing: compact ? 6 : 8
            width: 600
            Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: "Which payment was recorded wrongly?" }
            Repeater {
                model: screen.c.payments || []
                Btn {
                    required property var modelData
                    width: 600
                    height: paymentColumn.compact ? 48 : 56
                    size: 20
                    selected: modelData.on
                    enabled: modelData.enabled !== false
                    text: modelData.text
                    onTapped: screen.app.corrections.correctionPayment(modelData.position)
                }
            }
            Pager {
                visible: (screen.c.pages || 1) > 1
                barHeight: 48
                page: screen.c.page || 0
                pages: screen.c.pages || 1
                onTurned: function(delta) { screen.app.corrections.correctionTurn(delta) }
            }
            Label { width: 600; visible: !!screen.c.problem; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: screen.c.problem || "" }
            Label { visible: (screen.c.history || []).length > 0; font.pixelSize: Theme.fontBody; font.bold: true; color: Theme.textMuted; text: "Corrected before" }
            Repeater {
                model: screen.c.history || []
                Label {
                    required property var modelData
                    width: 600
                    wrapMode: Text.WordWrap
                    maximumLineCount: paymentColumn.compact ? 2 : 3
                    elide: Text.ElideRight
                    font.pixelSize: paymentColumn.compact ? Theme.fontSm : Theme.fontBodySm
                    color: Theme.textMuted
                    text: modelData
                }
            }
            Pager {
                visible: (screen.c.historyPages || 1) > 1
                barHeight: 48
                page: screen.c.historyPage || 0
                pages: screen.c.historyPages || 1
                onTurned: function(delta) { screen.app.corrections.correctionHistoryTurn(delta) }
            }
        }

        Column {
            x: 624; y: 64; spacing: 8
            width: 392
            visible: (screen.c.targets || []).length > 0
            Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: "How was it really paid?" }
            Grid {
                columns: 3; spacing: 8
                Repeater {
                    model: screen.c.targets || []
                    Btn { required property var modelData; width: 125; height: 48; size: 16; selected: modelData.on; text: modelData.name; onTapped: screen.app.corrections.correctionMethod(modelData.key) }
                }
            }
            Label { width: 392; visible: !!screen.c.cashNote; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: screen.c.cashNote || "" }
            Label { font.pixelSize: Theme.fontBody; font.bold: true; text: "Why?" }
            ReasonPicker {
                reasons: screen.c.reasons
                reason: screen.c.reason || ""
                buttonHeight: 48
                buttonSize: 16
                onReasonPicked: function(value) { screen.app.corrections.correctionReason(value) }
                onCustomTapped: screen.app.corrections.correctionTypeReason()
            }
        }

        // Below both columns, clear of the buttons that lead here, so that a double tap records nothing.
        Column {
            x: 8; y: 576; spacing: 4
            width: 1008
            Label { width: 1008; font.pixelSize: Theme.fontHeading; font.bold: true; wrapMode: Text.WordWrap; text: screen.c.preview || "" }
            Label { width: 1008; font.pixelSize: Theme.fontMd; wrapMode: Text.WordWrap; maximumLineCount: 3; text: screen.c.notes || "" }
        }
        Label { x: 464; y: 696; width: 552; wrapMode: Text.WordWrap; maximumLineCount: 3; color: Theme.danger; font.bold: true; text: screen.st.message }
        Btn {
            x: 8; y: 688; width: 440; height: 72; primary: true; size: 22
            visible: (screen.c.targets || []).length > 0
            text: "Record correction"
            enabled: !!screen.c.ready
            reason: screen.c.preview ? "Choose a reason" : "Choose how it was paid"
            onTapped: screen.app.corrections.correctionConfirm()
        }
    }

    Column {
        anchors.horizontalCenter: parent.horizontalCenter
        y: 160; spacing: 20
        visible: screen.done
        Label { anchors.horizontalCenter: parent.horizontalCenter; font.pixelSize: Theme.fontDisplaySm; font.bold: true; text: screen.done ? screen.c.done.title : "" }
        Label { width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontH2; text: screen.done ? screen.c.done.change : "" }
        Label { width: 800; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; font.pixelSize: Theme.fontLg; text: screen.done ? screen.c.done.cash : "" }
        Message { app: screen.app; width: 800; horizontalAlignment: Text.AlignHCenter; visible: text !== "" }
    }
    Btn { x: 348; y: 560; width: 328; height: 72; visible: screen.done; primary: true; size: 22; text: "Done"; onTapped: screen.app.corrections.correctionBack() }
}
