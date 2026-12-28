pragma ComponentBehavior: Bound
import QtQuick

// Persistent top-level admin tab bar rendered directly below Header.qml.
Row {
    id: nav
    required property var app
    property string active: ""
    property bool navEnabled: true
    readonly property var v: nav.app.view
    readonly property bool hasAgent: !!v.hasAgent
    x: 8
    y: 64
    spacing: 8

    Repeater {
        model: nav.hasAgent
            ? [
                { key: "admin", label: "Products" },
                { key: "refund", label: "Sales" },
                { key: "invoices", label: "Invoices" },
                { key: "payouts", label: "Payouts" },
                { key: "reports", label: "Reports" },
                { key: "settings", label: "Settings" },
                { key: "agent", label: "Agent proposals" }
            ]
            : [
                { key: "admin", label: "Products" },
                { key: "refund", label: "Sales" },
                { key: "invoices", label: "Invoices" },
                { key: "payouts", label: "Payouts" },
                { key: "reports", label: "Reports" },
                { key: "settings", label: "Settings" }
            ]
        Btn {
            required property var modelData
            width: nav.hasAgent ? 137 : 161
            height: 48
            size: nav.hasAgent ? 16 : 18
            enabled: nav.navEnabled
            selected: modelData.key === nav.active
            text: modelData.key === "agent" && nav.v.agentPending
                ? modelData.label + " (" + nav.v.agentPending + ")"
                : modelData.label
            onTapped: {
                if (nav.v.screen !== modelData.key) {
                    nav.app.go(modelData.key)
                }
            }
        }
    }
}
