pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    Component { id: payoutEntryComponent; PayoutEntry { app: screen.app } }
    Component { id: payoutReviewComponent; PayoutReview { app: screen.app } }
    Component { id: payoutDoneComponent; PayoutDone { app: screen.app } }
    Component { id: payoutHistoryComponent; PayoutHistory { app: screen.app } }
    Component { id: payoutListsComponent; PayoutLists { app: screen.app } }
    id: screen
    property var p: screen.app.payouts.view
    property string mode: p.mode || ""
    readonly property bool looking: mode === "history" && !!(p.looking && p.looking.title)
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: !screen.p.clerkPayouts
        section: true
        exitShown: !screen.p.clerkPayouts
        title: "Payouts"
        backText: screen.mode === "done" ? "" : screen.mode === "review" ? "Pay out" : screen.mode === "reverse" ? "Payout"
            : screen.mode === "export" ? "Payouts" : screen.looking ? "History" : screen.p.clerkPayouts ? "Sale" : "Admin"
        navEnabled: !(screen.p.files && screen.p.files.busy)
        onBack: {
            if (screen.mode === "review") screen.app.payouts.payoutChange()
            else if (screen.mode === "reverse") screen.app.payouts.payoutKeep()
            else if (screen.mode === "export") screen.app.payouts.payoutCancelExport()
            else if (screen.looking) screen.app.payouts.payoutLook(0)
            else screen.app.go(screen.p.clerkPayouts ? "sell" : "admin_home")
        }
    }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: !screen.p.clerkPayouts && screen.mode !== "done" && screen.mode !== "reverse" && screen.mode !== "export"
        Repeater {
            model: [["pay", "Pay out"], ["history", "History"], ["payees", "Payees"], ["kinds", "Kinds"], ["rates", "Rates"]]
            Btn { required property var modelData; width: 195; selected: screen.p.tab === modelData[0]; text: modelData[1]; onTapped: screen.app.payouts.payoutTab(modelData[0]) }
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
            onUp: screen.app.payouts.payoutUp()
            onPicked: function(path) { screen.app.payouts.payoutBrowse(path) }
            onRoot: function(path) { screen.app.payouts.payoutBrowse(path) }
            onTurned: function(delta) { screen.app.payouts.payoutFolderTurn(delta) }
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
        Btn { x: 624; y: 392; width: 392; height: 64; text: "Cancel"; enabled: !(screen.p.files && screen.p.files.busy); onTapped: screen.app.payouts.payoutCancelExport() }
        Btn { x: 624; y: 480; width: 392; height: 64; primary: true; text: "Save here"; enabled: !(screen.p.files && screen.p.files.busy); onTapped: screen.app.payouts.payoutSaveHere() }
    }

    // Busy overlay while off-UI-thread work runs
    BusyOverlay {
        visible: !!(screen.p.files && screen.p.files.busy)
        text: (screen.p.files && screen.p.files.busyText) || "Working..."
    }
}
