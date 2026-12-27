pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: root
    required property var app
    width: 1024
    height: 768
    color: "#20262c"

    Component { id: setupScreen; SetupScreen { app: root.app } }
    Component { id: startScreen; StartScreen { app: root.app } }
    Component { id: sellScreen; SellScreen { app: root.app } }
    Component { id: payScreen; PayScreen { app: root.app } }
    Component { id: savedScreen; SavedScreen { app: root.app } }
    Component { id: adminScreen; AdminScreen { app: root.app } }
    Component { id: agentScreen; AgentScreen { app: root.app } }
    Component { id: importScreen; ImportScreen { app: root.app } }
    Component { id: refundScreen; RefundScreen { app: root.app } }
    Component { id: closeScreen; CloseScreen { app: root.app } }
    Component { id: payoutScreen; PayoutScreen { app: root.app } }
    Component { id: reportScreen; ReportScreen { app: root.app } }
    Component { id: invoiceScreen; InvoiceScreen { app: root.app } }
    Component { id: methodScreen; MethodScreen { app: root.app } }
    Component { id: settingsScreen; SettingsScreen { app: root.app } }
    Component { id: devicesScreen; DevicesScreen { app: root.app } }
    Component { id: drawerScreen; DrawerScreen { app: root.app } }
    Component { id: lockScreen; LockScreen { app: root.app } }
    Component { id: nameScreen; NameScreen { app: root.app } }

    Rectangle {
        anchors.centerIn: parent
        width: 1024
        height: 768
        scale: Math.min(parent.width / width, parent.height / height)
        color: "#eef1f4"
        clip: true

        Loader {
            anchors.fill: parent
            sourceComponent: {
                switch (root.app.view.screen) {
                case "setup": return setupScreen
                case "start": return startScreen
                case "pay": return payScreen
                case "saved": return savedScreen
                case "admin": return adminScreen
                case "agent": return agentScreen
                case "import": return importScreen
                case "refund": return refundScreen
                case "close": return closeScreen
                case "payouts": return payoutScreen
                case "reports": return reportScreen
                case "invoices": return invoiceScreen
                case "methods": return methodScreen
                case "settings": return settingsScreen
                case "devices": return devicesScreen
                default: return sellScreen
                }
            }
        }
        Loader {
            anchors.fill: parent
            sourceComponent: root.app.view.drawer.kind ? drawerScreen : null
        }
        Loader {
            anchors.fill: parent
            sourceComponent: root.app.view.lock.title ? lockScreen : root.app.view.naming.title ? nameScreen : null
        }
    }
}
