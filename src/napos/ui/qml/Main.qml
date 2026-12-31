pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: componentRoot
    required property Controller app
    property string activeBackTarget: ""
    Component { id: setupScreenComponent; SetupScreen { app: componentRoot.app } }
    Component { id: backupScreenComponent; BackupScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: configScreenComponent; ConfigScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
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
    Component { id: promotionsScreenComponent; PromotionsScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: taxScreenComponent; TaxScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: shopScreenComponent; ShopScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: brandingScreenComponent; BrandingScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: devicesScreenComponent; DevicesScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: giftCardScreenComponent; GiftCardScreen { id: screenItem; app: componentRoot.app; Binding { target: componentRoot; property: "activeBackTarget"; value: screenItem.backTarget } } }
    Component { id: sellScreenComponent; SellScreen { app: componentRoot.app } }
    Component { id: drawerScreenComponent; DrawerScreen { app: componentRoot.app } }
    Component { id: adminHomeScanModalComponent; AdminHomeScanModal { app: componentRoot.app } }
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

    readonly property bool drawerOpen: !!componentRoot.nav.drawer.kind
    readonly property bool adminHomeScanOpen: !!(componentRoot.nav.adminHomeScan && componentRoot.nav.adminHomeScan.open)
    readonly property bool receiptPreviewOpen: !!(componentRoot.nav.receiptPreview && componentRoot.nav.receiptPreview.open)
    readonly property bool modalOpen: !!(componentRoot.nav.lock.title || componentRoot.nav.naming.title)
    readonly property int activeOverlayRank: componentRoot.modalOpen ? 4
        : componentRoot.receiptPreviewOpen ? 3
        : componentRoot.adminHomeScanOpen ? 2
        : componentRoot.drawerOpen ? 1
        : 0

    property bool trappingFocus: false
    property Item savedScreenFocus: null
    property int lastOverlayRank: 0

    function focusTargetsIn(scope: Item): list<Item> {
        const targets = []
        const stack = [scope]
        while (stack.length > 0) {
            const item = stack.pop()
            if (!item || !item.visible || !item.enabled) continue
            if (item.activeFocusOnTab) targets.push(item)
            const kids = item.children
            for (let i = kids.length - 1; i >= 0; --i) {
                if (kids[i]) stack.push(kids[i])
            }
        }
        return targets
    }

    function stepFocusIn(scope: Item, delta: int) {
        const targets = componentRoot.focusTargetsIn(scope)
        if (targets.length === 0) return
        let current = -1
        for (let i = 0; i < targets.length; ++i) {
            if (targets[i].activeFocus) {
                current = i
                break
            }
        }
        const nextIndex = current < 0
            ? (delta > 0 ? 0 : targets.length - 1)
            : (current + delta + targets.length) % targets.length
        targets[nextIndex].forceActiveFocus(delta > 0 ? Qt.TabFocusReason : Qt.BacktabFocusReason)
    }

    function trapFocusIn(scope: Item, expectedRank: int) {
        if (componentRoot.trappingFocus || componentRoot.activeOverlayRank !== expectedRank) return
        componentRoot.trappingFocus = true
        const targets = componentRoot.focusTargetsIn(scope)
        if (targets.length === 0) {
            scope.forceActiveFocus()
        } else {
            let lastFocused = -1
            for (let i = 0; i < targets.length; ++i) {
                if (targets[i].focus) {
                    lastFocused = i
                    break
                }
            }
            const wrapToEnd = lastFocused === 0 && targets.length > 1
            const nextIndex = wrapToEnd ? targets.length - 1 : 0
            targets[nextIndex].forceActiveFocus(wrapToEnd ? Qt.BacktabFocusReason : Qt.TabFocusReason)
        }
        componentRoot.trappingFocus = false
    }

    function syncOverlayFocus() {
        if (componentRoot.modalOpen) {
            modalScope.forceActiveFocus()
        } else if (componentRoot.receiptPreviewOpen) {
            receiptPreviewScope.forceActiveFocus()
        } else if (componentRoot.adminHomeScanOpen) {
            adminHomeScanScope.forceActiveFocus()
        } else if (componentRoot.drawerOpen) {
            drawerScope.forceActiveFocus()
        } else {
            const saved = componentRoot.savedScreenFocus
            componentRoot.savedScreenFocus = null
            if (saved && saved.visible && saved.enabled) {
                saved.forceActiveFocus()
            } else {
                screenScope.forceActiveFocus()
            }
        }
    }

    onActiveOverlayRankChanged: {
        if (componentRoot.lastOverlayRank === 0 && componentRoot.activeOverlayRank > 0) {
            const targets = componentRoot.focusTargetsIn(screenScope)
            let focused = null
            for (let i = 0; i < targets.length; ++i) {
                if (targets[i].activeFocus) {
                    focused = targets[i]
                    break
                }
            }
            componentRoot.savedScreenFocus = focused
        }
        componentRoot.lastOverlayRank = componentRoot.activeOverlayRank
        Qt.callLater(componentRoot.syncOverlayFocus)
    }

    Rectangle {
        objectName: "clerkCanvas"
        anchors.centerIn: parent
        width: 1024
        height: 768
        scale: Math.min(parent.width / width, parent.height / height)
        color: Theme.canvasBg
        clip: true

        FocusScope {
            id: screenScope
            objectName: "screenFocusScope"
            anchors.fill: parent
            focus: true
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
                    case "promotions": return promotionsScreenComponent
                    case "tax": return taxScreenComponent
                    case "shop": return shopScreenComponent
                    case "branding": return brandingScreenComponent
                    case "devices": return devicesScreenComponent
                    case "backups": return backupScreenComponent
                    case "config": return configScreenComponent
                    case "gift_cards": return giftCardScreenComponent
                    default: return sellScreenComponent
                    }
                }
            }
        }
        FocusScope {
            id: drawerScope
            objectName: "drawerFocusScope"
            anchors.fill: parent
            visible: componentRoot.drawerOpen
            onActiveFocusChanged: if (!drawerScope.activeFocus && componentRoot.activeOverlayRank === 1) componentRoot.trapFocusIn(drawerScope, 1)
            Keys.onTabPressed: function(event) {
                componentRoot.stepFocusIn(drawerScope, 1)
                event.accepted = true
            }
            Keys.onBacktabPressed: function(event) {
                componentRoot.stepFocusIn(drawerScope, -1)
                event.accepted = true
            }
            Loader {
                id: drawerLoader
                anchors.fill: parent
                sourceComponent: componentRoot.drawerOpen ? drawerScreenComponent : null
                onLoaded: Qt.callLater(componentRoot.syncOverlayFocus)
            }
        }
        FocusScope {
            id: adminHomeScanScope
            objectName: "adminHomeScanFocusScope"
            anchors.fill: parent
            visible: componentRoot.adminHomeScanOpen
            onActiveFocusChanged: if (!adminHomeScanScope.activeFocus && componentRoot.activeOverlayRank === 2) componentRoot.trapFocusIn(adminHomeScanScope, 2)
            Keys.onTabPressed: function(event) {
                componentRoot.stepFocusIn(adminHomeScanScope, 1)
                event.accepted = true
            }
            Keys.onBacktabPressed: function(event) {
                componentRoot.stepFocusIn(adminHomeScanScope, -1)
                event.accepted = true
            }
            Keys.onEscapePressed: function(event) {
                componentRoot.app.dismissAdminHomeScan()
                event.accepted = true
            }
            Loader {
                id: adminHomeScanLoader
                anchors.fill: parent
                sourceComponent: componentRoot.adminHomeScanOpen ? adminHomeScanModalComponent : null
                onLoaded: Qt.callLater(componentRoot.syncOverlayFocus)
            }
        }
        FocusScope {
            id: receiptPreviewScope
            objectName: "receiptPreviewFocusScope"
            anchors.fill: parent
            visible: componentRoot.receiptPreviewOpen
            onActiveFocusChanged: if (!receiptPreviewScope.activeFocus && componentRoot.activeOverlayRank === 3) componentRoot.trapFocusIn(receiptPreviewScope, 3)
            Keys.onTabPressed: function(event) {
                componentRoot.stepFocusIn(receiptPreviewScope, 1)
                event.accepted = true
            }
            Keys.onBacktabPressed: function(event) {
                componentRoot.stepFocusIn(receiptPreviewScope, -1)
                event.accepted = true
            }
            Loader {
                id: receiptPreviewLoader
                anchors.fill: parent
                sourceComponent: componentRoot.receiptPreviewOpen ? receiptPreviewModalComponent : null
                onLoaded: Qt.callLater(componentRoot.syncOverlayFocus)
            }
        }
        FocusScope {
            id: modalScope
            objectName: "modalFocusScope"
            anchors.fill: parent
            visible: componentRoot.modalOpen
            onActiveFocusChanged: if (!modalScope.activeFocus && componentRoot.activeOverlayRank === 4) componentRoot.trapFocusIn(modalScope, 4)
            Keys.onTabPressed: function(event) {
                componentRoot.stepFocusIn(modalScope, 1)
                event.accepted = true
            }
            Keys.onBacktabPressed: function(event) {
                componentRoot.stepFocusIn(modalScope, -1)
                event.accepted = true
            }
            Loader {
                id: modalLoader
                anchors.fill: parent
                sourceComponent: componentRoot.nav.lock.title ? lockScreenComponent : componentRoot.nav.naming.title ? nameScreenComponent : null
                onLoaded: Qt.callLater(componentRoot.syncOverlayFocus)
            }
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
