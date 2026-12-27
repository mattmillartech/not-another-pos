import QtQuick

Item {
    id: screen
    property var v: app.view
    property var p: v.payouts
    property string mode: p.mode || ""
    Header { title: "ADMIN  \u00b7  Payouts"; admin: true; bannerRight: 688 }
    Btn { x: 696; y: 4; width: 144; height: 48; text: "Admin"; onTapped: app.go("admin") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: app.go("sell") }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: screen.mode !== "done" && screen.mode !== "reverse"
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
}
