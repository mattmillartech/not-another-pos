pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: componentRoot
    required property Controller app
    property string activeBackTarget: ""
    Component { id: setupScreenComponent; SetupScreen { app: componentRoot.app } }
    Component { id: backupScreenComponent; BackupScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: startScreenComponent; StartScreen { app: componentRoot.app } }
    Component { id: payScreenComponent; PayScreen { app: componentRoot.app } }
    Component { id: savedScreenComponent; SavedScreen { app: componentRoot.app } }
    Component { id: adminHomeScreenComponent; AdminHomeScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: adminScreenComponent; AdminScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: agentScreenComponent; AgentScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: importScreenComponent; ImportScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: refundScreenComponent; RefundScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: correctionScreenComponent; CorrectionScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: closeScreenComponent; CloseScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: closeDoneScreenComponent; CloseDoneScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: payoutScreenComponent; PayoutScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: reportScreenComponent; ReportScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: invoiceScreenComponent; InvoiceScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: customersScreenComponent; CustomersScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: methodScreenComponent; MethodScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: staffScreenComponent; StaffScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: settingsScreenComponent; SettingsScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: taxScreenComponent; TaxScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: shopScreenComponent; ShopScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: brandingScreenComponent; BrandingScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: devicesScreenComponent; DevicesScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: giftCardScreenComponent; GiftCardScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: sellScreenComponent; SellScreen { app: componentRoot.app } }
    Component { id: drawerScreenComponent; DrawerScreen { app: componentRoot.app } }
    Component { id: receiptPreviewModalComponent; ReceiptPreviewModal { app: componentRoot.app } }
    Component { id: lockScreenComponent; LockScreen { app: componentRoot.app } }
    Component { id: nameScreenComponent; NameScreen { app: componentRoot.app } }
    width: 1024
    height: 768
    color: Theme.windowBg
    readonly property var activeTheme: componentRoot.app.theme
    onActiveThemeChanged: Theme.applyPalette(componentRoot.activeTheme)
    Component.onCompleted: Theme.applyPalette(componentRoot.activeTheme)

    // Where an admin screen stands: the screen, and where its Back leads.
    readonly property var nav: componentRoot.app.navigation
    readonly property string place: componentRoot.nav.screen + "|" + componentRoot.activeBackTarget
    property bool wasAdmin: false
    onPlaceChanged: {
        const admin = !!componentRoot.nav.adminScreen
        if (admin || componentRoot.wasAdmin) shieldTimer.restart()
        componentRoot.wasAdmin = admin
    }
    Timer { id: shieldTimer; interval: Qt.styleHints.mouseDoubleClickInterval } // qmllint disable missing-property
    // The passcode asked from the unknown-code card opens, and cancels back, under the same finger.
    readonly property bool askedFromCard: !!componentRoot.nav.lock.title && !!componentRoot.nav.unknownCode
    onAskedFromCardChanged: shieldTimer.restart()

    Rectangle {
        objectName: "clerkCanvas"
        anchors.centerIn: parent
        width: 1024
        height: 768
        scale: Math.min(parent.width / width, parent.height / height)
        color: Theme.canvasBg
        clip: true

        Loader {
            id: screenLoader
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
                case "branding": return brandingScreenComponent
                case "devices": return devicesScreenComponent
                case "backups": return backupScreenComponent
                case "gift_cards": return giftCardScreenComponent
                default: return sellScreenComponent
                }
            }
        }
        Loader {
            anchors.fill: parent
            sourceComponent: componentRoot.nav.drawer.kind ? drawerScreenComponent : null
        }
        Loader {
            anchors.fill: parent
            sourceComponent: (componentRoot.nav.receiptPreview && componentRoot.nav.receiptPreview.open) ? receiptPreviewModalComponent : null
        }
        Loader {
            anchors.fill: parent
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
