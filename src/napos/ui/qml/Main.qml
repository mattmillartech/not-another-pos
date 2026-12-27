import QtQuick

Rectangle {
    width: 1024
    height: 768
    color: "#20262c"

    Rectangle {
        anchors.centerIn: parent
        width: 1024
        height: 768
        scale: Math.min(parent.width / width, parent.height / height)
        color: "#eef1f4"
        clip: true

        Loader {
            anchors.fill: parent
            source: {
                switch (app.view.screen) {
                case "recovery": return "RecoveryScreen.qml"
                case "setup": return "SetupScreen.qml"
                case "start": return "StartScreen.qml"
                case "pay": return "PayScreen.qml"
                case "saved": return "SavedScreen.qml"
                case "admin": return "AdminScreen.qml"
                case "agent": return "AgentScreen.qml"
                case "import": return "ImportScreen.qml"
                case "refund": return "RefundScreen.qml"
                case "close": return "CloseScreen.qml"
                case "payouts": return "PayoutScreen.qml"
                case "reports": return "ReportScreen.qml"
                case "invoices": return "InvoiceScreen.qml"
                case "methods": return "MethodScreen.qml"
                case "settings": return "SettingsScreen.qml"
                case "backup": return "BackupScreen.qml"
                case "devices": return "DevicesScreen.qml"
                default: return "SellScreen.qml"
                }
            }
        }
        Loader {
            anchors.fill: parent
            source: app.view.drawer.kind ? "DrawerScreen.qml" : ""
        }
        Loader {
            anchors.fill: parent
            source: app.view.lock.title ? "LockScreen.qml" : app.view.naming.title ? "NameScreen.qml" : ""
        }
    }
}
