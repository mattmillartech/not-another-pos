import QtQuick

Item {
    id: screen
    property var v: app.view
    property var p: v.payouts
    property string mode: p.mode || ""
    Header { title: "ADMIN  \u00b7  Payouts"; admin: true; bannerRight: 688 }
    Btn { x: 696; y: 4; width: 144; height: 48; text: "Admin"; enabled: !(screen.p.files && screen.p.files.busy); onTapped: app.go("admin") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; enabled: !(screen.p.files && screen.p.files.busy); onTapped: app.go("sell") }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: screen.mode !== "done" && screen.mode !== "reverse" && screen.mode !== "export"
        Repeater {
            model: [["pay", "Pay out"], ["history", "History"], ["payees", "Payees"], ["kinds", "Kinds"], ["rates", "Rates"]]
            Btn { width: 195; selected: screen.p.tab === modelData[0]; text: modelData[1]; onTapped: app.payoutTab(modelData[0]) }
        }
    }
    Loader {
        anchors.fill: parent
        source: {
            switch (screen.mode) {
            case "payee":
            case "amount":
            case "stock": return "PayoutEntry.qml"
            case "review": return "PayoutReview.qml"
            case "done": return "PayoutDone.qml"
            case "history":
            case "reverse": return "PayoutHistory.qml"
            case "setup": return "PayoutLists.qml"
            default: return ""
            }
        }
    }

    // ----- where to save filtered payout CSV -----
    Item {
        y: 120
        visible: screen.mode === "export"
        Label { x: 16; y: -48; width: 992; font.pixelSize: 22; font.bold: true; text: "Where should the payouts be saved?" }
        FolderList {
            x: 8
            f: screen.p.files || ({})
            empty: "No folders in here. The payouts can still be saved here."
            onUp: app.payoutUp()
            onPicked: function(path) { app.payoutBrowse(path) }
            onRoot: function(path) { app.payoutBrowse(path) }
            onTurned: function(delta) { app.payoutFolderTurn(delta) }
        }
        Column {
            x: 624
            width: 392
            spacing: 16
            Label { width: 392; font.bold: true; text: "File" }
            Label { width: 392; wrapMode: Text.WrapAnywhere; text: screen.p.fileName || "" }
            Label { width: 392; wrapMode: Text.WordWrap; color: "#4a545e"; text: "If there is one of that name already, this one gets a number and nothing is replaced." }
            Label { width: 392; wrapMode: Text.WordWrap; color: "#4a545e"; text: "The file is not encrypted: anyone who has it can read it." }
            Label { width: 392; wrapMode: Text.WordWrap; font.bold: true; color: "#a3261b"; text: screen.p.files ? screen.p.files.error : "" }
        }
        Btn { x: 624; y: 392; width: 392; height: 64; text: "Cancel"; enabled: !(screen.p.files && screen.p.files.busy); onTapped: app.payoutCancelExport() }
        Btn { x: 624; y: 480; width: 392; height: 64; primary: true; text: "Save here"; enabled: !(screen.p.files && screen.p.files.busy); onTapped: app.payoutSaveHere() }
    }
}
