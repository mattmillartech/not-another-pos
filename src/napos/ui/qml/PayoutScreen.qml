pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var p: screen.v.payouts
    property string mode: screen.p.mode || ""

    Component { id: payoutEntry; PayoutEntry { app: screen.app } }
    Component { id: payoutReview; PayoutReview { app: screen.app } }
    Component { id: payoutDone; PayoutDone { app: screen.app } }
    Component { id: payoutHistory; PayoutHistory { app: screen.app } }
    Component { id: payoutLists; PayoutLists { app: screen.app } }

    Header { app: screen.app; title: "ADMIN  \u00b7  Payouts"; admin: true; bannerRight: 688 }
    Btn { x: 696; y: 4; width: 144; height: 48; text: "Admin"; onTapped: screen.app.go("admin") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: screen.app.go("sell") }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: screen.mode !== "done" && screen.mode !== "reverse"
        Repeater {
            model: [["pay", "Pay out"], ["history", "History"], ["payees", "Payees"], ["kinds", "Kinds"], ["rates", "Rates"]]
            Btn { required property var modelData; width: 195; selected: screen.p.tab === modelData[0]; text: modelData[1]; onTapped: screen.app.payoutTab(modelData[0]) }
        }
    }
    Loader {
        anchors.fill: parent
        sourceComponent: {
            switch (screen.mode) {
            case "payee":
            case "amount":
            case "stock": return payoutEntry
            case "review": return payoutReview
            case "done": return payoutDone
            case "history":
            case "reverse": return payoutHistory
            case "setup": return payoutLists
            default: return null
            }
        }
    }
}
