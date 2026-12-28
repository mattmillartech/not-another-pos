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
    Header { app: screen.app; title: "ADMIN  \u00b7  Payouts"; admin: true; adminNav: true; navEnabled: !(screen.p.files && screen.p.files.busy) }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: screen.mode !== "done" && screen.mode !== "reverse" && screen.mode !== "export"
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
    ExportFolderPanel {
        visible: screen.mode === "export"
        files: screen.p.files || ({})
        fileName: screen.p.fileName || ""
        heading: "Where should the payouts be saved?"
        emptyText: "No folders in here. The payouts can still be saved here."
        onUp: screen.app.payoutUp()
        onBrowse: function(path) { screen.app.payoutBrowse(path) }
        onTurned: function(delta) { screen.app.payoutFolderTurn(delta) }
        onCancel: screen.app.payoutCancelExport()
        onSaveHere: screen.app.payoutSaveHere()
    }
}
