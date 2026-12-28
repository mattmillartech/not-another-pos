pragma ComponentBehavior: Bound
import QtQuick

// Unified left-rail sub-navigation shared by SettingsScreen and its five sub-screens.
Column {
    id: rail
    required property var app
    property string active: ""
    property bool navEnabled: true
    readonly property var v: rail.app.view
    x: 8
    y: 120
    width: 172
    spacing: 8

    Btn {
        width: rail.width
        height: 56
        size: 16
        enabled: rail.navEnabled
        selected: rail.active === "settings"
        text: "Tax & discounts"
        onTapped: {
            if (rail.v.screen !== "settings") {
                rail.app.go("settings")
            }
        }
    }
    Btn {
        width: rail.width
        height: 56
        size: 16
        enabled: rail.navEnabled
        selected: rail.active === "staff"
        text: "Staff"
        onTapped: {
            if (rail.v.screen !== "staff") {
                rail.app.go("staff")
            }
        }
    }
    Btn {
        width: rail.width
        height: 56
        size: 16
        enabled: rail.navEnabled
        selected: rail.active === "shop"
        text: "Shop & receipts"
        onTapped: {
            if (rail.v.screen !== "shop") {
                rail.app.go("shop")
            }
        }
    }
    Btn {
        width: rail.width
        height: 56
        size: 16
        enabled: rail.navEnabled
        selected: rail.active === "methods"
        text: "Other payment methods"
        onTapped: {
            if (rail.v.screen !== "methods") {
                rail.app.go("methods")
            }
        }
    }
    Btn {
        width: rail.width
        height: 56
        size: 16
        visible: !!rail.v.hasHardware
        enabled: rail.navEnabled
        selected: rail.active === "devices"
        text: "Printer, drawer and scale"
        onTapped: {
            if (rail.v.screen !== "devices") {
                rail.app.go("devices")
            }
        }
    }
    Btn {
        width: rail.width
        height: 56
        size: 16
        visible: !!rail.v.canBackUp
        enabled: rail.navEnabled
        selected: rail.active === "backups"
        text: "Backups"
        onTapped: {
            if (rail.v.screen !== "backups") {
                rail.app.go("backups")
            }
        }
    }
}
