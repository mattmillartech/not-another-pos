import QtQuick

Item {
    required property var app
    Component { id: payoutEntryComponent; PayoutEntry { app: screen.app } }
    Component { id: payoutReviewComponent; PayoutReview { app: screen.app } }
    Component { id: payoutDoneComponent; PayoutDone { app: screen.app } }
    Component { id: payoutHistoryComponent; PayoutHistory { app: screen.app } }
    Component { id: payoutListsComponent; PayoutLists { app: screen.app } }
    id: screen
    property var v: screen.app.view
    property var p: v.payouts
    property string mode: p.mode || ""
    readonly property bool looking: mode === "history" && !!(p.looking && p.looking.title)
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: !screen.v.clerkPayouts
        section: true
        exitShown: !screen.v.clerkPayouts
        title: "Payouts"
        backText: screen.mode === "done" ? "" : screen.mode === "review" ? "Pay out" : screen.mode === "reverse" ? "Payout"
            : screen.mode === "export" ? "Payouts" : screen.looking ? "History" : screen.v.clerkPayouts ? "Sale" : "Admin"
        navEnabled: !(screen.p.files && screen.p.files.busy)
        onBack: {
            if (screen.mode === "review") screen.app.payoutChange()
            else if (screen.mode === "reverse") screen.app.payoutKeep()
            else if (screen.mode === "export") screen.app.payoutCancelExport()
            else if (screen.looking) screen.app.payoutLook(0)
            else screen.app.go(screen.v.clerkPayouts ? "sell" : "admin_home")
        }
    }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: !screen.v.clerkPayouts && screen.mode !== "done" && screen.mode !== "reverse" && screen.mode !== "export"
        Repeater {
            model: [["pay", "Pay out"], ["history", "History"], ["payees", "Payees"], ["kinds", "Kinds"], ["rates", "Rates"]]
            Btn { width: 195; selected: screen.p.tab === modelData[0]; text: modelData[1]; onTapped: screen.app.payoutTab(modelData[0]) }
        }
    }
    Loader {
        anchors.fill: parent
        sourceComponent: {
            switch (screen.mode) {
            case "payee":
            case "amount":
            case "stock": return payoutEntryComponent
            case "review": return payoutReviewComponent
            case "done": return payoutDoneComponent
            case "history":
            case "reverse": return payoutHistoryComponent
            case "setup": return payoutListsComponent
            default: return null
            }
        }
    }

    // ----- where to save filtered payout CSV -----
    Item {
        y: 120
        visible: screen.mode === "export"
        Label { x: 16; y: -48; width: 992; font.pixelSize: Theme.fontTitle; font.bold: true; text: "Where should the payouts be saved?" }
        FolderList {
            x: 8
            f: screen.p.files || ({})
            empty: "No folders in here. The payouts can still be saved here."
            onUp: screen.app.payoutUp()
            onPicked: function(path) { screen.app.payoutBrowse(path) }
            onRoot: function(path) { screen.app.payoutBrowse(path) }
            onTurned: function(delta) { screen.app.payoutFolderTurn(delta) }
        }
        Column {
            x: 624
            width: 392
            spacing: 16
            Label { width: 392; font.bold: true; text: "File" }
            Label { width: 392; wrapMode: Text.WrapAnywhere; text: screen.p.fileName || "" }
            Label { width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "If there is one of that name already, this one gets a number and nothing is replaced." }
            Label { width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "The file is not encrypted: anyone who has it can read it." }
            Label { width: 392; wrapMode: Text.WordWrap; font.bold: true; color: Theme.danger; text: screen.p.files ? screen.p.files.error : "" }
        }
        Btn { x: 624; y: 392; width: 392; height: 64; text: "Cancel"; enabled: !(screen.p.files && screen.p.files.busy); onTapped: screen.app.payoutCancelExport() }
        Btn { x: 624; y: 480; width: 392; height: 64; primary: true; text: "Save here"; enabled: !(screen.p.files && screen.p.files.busy); onTapped: screen.app.payoutSaveHere() }
    }

    // Busy overlay while off-UI-thread work runs
    Rectangle {
        anchors.fill: parent
        visible: !!(screen.p.files && screen.p.files.busy)
        color: Theme.scrimBusy
        MouseArea { anchors.fill: parent }
        Rectangle {
            anchors.centerIn: parent
            width: 420; height: 120; radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.selected
            border.width: 2
            Label {
                anchors.centerIn: parent
                font.pixelSize: Theme.fontTitle
                font.bold: true
                text: (screen.p.files && screen.p.files.busyText) || "Working..."
            }
        }
    }
}
