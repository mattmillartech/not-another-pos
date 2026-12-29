pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: componentRoot
    required property var app
    Component { id: setupScreenComponent; SetupScreen { app: componentRoot.app } }
    Component { id: backupScreenComponent; BackupScreen { app: componentRoot.app } }
    Component { id: startScreenComponent; StartScreen { app: componentRoot.app } }
    Component { id: payScreenComponent; PayScreen { app: componentRoot.app } }
    Component { id: savedScreenComponent; SavedScreen { app: componentRoot.app } }
    Component { id: adminHomeScreenComponent; AdminHomeScreen { app: componentRoot.app } }
    Component { id: adminScreenComponent; AdminScreen { app: componentRoot.app } }
    Component { id: agentScreenComponent; AgentScreen { app: componentRoot.app } }
    Component { id: importScreenComponent; ImportScreen { app: componentRoot.app } }
    Component { id: refundScreenComponent; RefundScreen { app: componentRoot.app } }
    Component { id: correctionScreenComponent; CorrectionScreen { app: componentRoot.app } }
    Component { id: closeScreenComponent; CloseScreen { app: componentRoot.app } }
    Component { id: closeDoneScreenComponent; CloseDoneScreen { app: componentRoot.app } }
    Component { id: payoutScreenComponent; PayoutScreen { app: componentRoot.app } }
    Component { id: reportScreenComponent; ReportScreen { app: componentRoot.app } }
    Component { id: invoiceScreenComponent; InvoiceScreen { app: componentRoot.app } }
    Component { id: customersScreenComponent; CustomersScreen { app: componentRoot.app } }
    Component { id: methodScreenComponent; MethodScreen { app: componentRoot.app } }
    Component { id: staffScreenComponent; StaffScreen { app: componentRoot.app } }
    Component { id: settingsScreenComponent; SettingsScreen { app: componentRoot.app } }
    Component { id: taxScreenComponent; TaxScreen { app: componentRoot.app } }
    Component { id: shopScreenComponent; ShopScreen { app: componentRoot.app } }
    Component { id: devicesScreenComponent; DevicesScreen { app: componentRoot.app } }
    Component { id: giftCardScreenComponent; GiftCardScreen { app: componentRoot.app } }
    Component { id: sellScreenComponent; SellScreen { app: componentRoot.app } }
    Component { id: drawerScreenComponent; DrawerScreen { app: componentRoot.app } }
    Component { id: receiptPreviewModalComponent; ReceiptPreviewModal { app: componentRoot.app } }
    Component { id: lockScreenComponent; LockScreen { app: componentRoot.app } }
    Component { id: nameScreenComponent; NameScreen { app: componentRoot.app } }
    width: 1024
    height: 768
    color: Theme.windowBg

    // Where an admin screen stands: the screen, and where its Back leads.
    readonly property var nav: componentRoot.app.navigation
    // Only screens with a Back control expose backTarget.
    readonly property string place: nav.screen + "|" + (screenLoader.item && screenLoader.item.backTarget !== undefined ? screenLoader.item.backTarget : "") // qmllint disable missing-property
    property bool wasAdmin: false
    onPlaceChanged: {
        const admin = !!nav.adminScreen
        if (admin || wasAdmin) shieldTimer.restart()
        wasAdmin = admin
    }
    // QStyleHints is exposed as QObject in the Qt type descriptions.
    Timer { id: shieldTimer; interval: Qt.styleHints.mouseDoubleClickInterval } // qmllint disable missing-property
    // The passcode asked from the unknown-code card opens, and cancels back, under the same finger.
    readonly property bool askedFromCard: !!nav.lock.title && !!nav.unknownCode
    onAskedFromCardChanged: shieldTimer.restart()

    Rectangle {
        anchors.centerIn: parent
        width: 1024
        height: 768
        scale: Math.min(parent.width / width, parent.height / height)
        color: Theme.canvasBg
        clip: true

        Loader {
            id: screenLoader
            enabled: !drawerLoader.activeOverlay && !previewLoader.activeOverlay && !promptLoader.activeOverlay
            anchors.fill: parent
            sourceComponent: {
                switch (componentRoot.nav.screen) {
                case "setup": return setupScreenComponent
                case "start": return startScreenComponent
                case "pay": return payScreenComponent
                case "saved": return savedScreenComponent
                case "admin_home": return adminHomeScreenComponent
                case "admin": return adminScreenComponent
                case "agent": return agentScreenComponent
                case "import": return importScreenComponent
                case "refund": return refundScreenComponent
                case "correction": return correctionScreenComponent
                case "close": return closeScreenComponent
                case "close_done": return closeDoneScreenComponent
                case "payouts": return payoutScreenComponent
                case "reports": return reportScreenComponent
                case "invoices": return invoiceScreenComponent
                case "customers": return customersScreenComponent
                case "methods": return methodScreenComponent
                case "staff": return staffScreenComponent
                case "settings": return settingsScreenComponent
                case "tax": return taxScreenComponent
                case "shop": return shopScreenComponent
                case "devices": return devicesScreenComponent
                case "backups": return backupScreenComponent
                case "gift_cards": return giftCardScreenComponent
                default: return sellScreenComponent
                }
            }
        }
        Loader {
            anchors.fill: parent
            id: drawerLoader
            readonly property bool activeOverlay: sourceComponent !== null
            enabled: !previewLoader.activeOverlay && !promptLoader.activeOverlay
            sourceComponent: componentRoot.nav.drawer.kind ? drawerScreenComponent : null
        }
        Loader {
            anchors.fill: parent
            id: previewLoader
            readonly property bool activeOverlay: sourceComponent !== null
            enabled: !promptLoader.activeOverlay
            sourceComponent: (componentRoot.nav.receiptPreview && componentRoot.nav.receiptPreview.open) ? receiptPreviewModalComponent : null
        }
        Loader {
            anchors.fill: parent
            id: promptLoader
            readonly property bool activeOverlay: sourceComponent !== null
            sourceComponent: componentRoot.nav.lock.title ? lockScreenComponent : componentRoot.nav.naming.title ? nameScreenComponent : null
        }
        // The second tap of a double tap must not reach what has just taken this one's place.
        // Touches and clicks only: the scanner and keyboard are not held up.
        MouseArea {
            objectName: "inputShield"
            anchors.fill: parent
            enabled: shieldTimer.running
            acceptedButtons: Qt.AllButtons
        }
    }
}
