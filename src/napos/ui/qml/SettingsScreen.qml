pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic as Controls

// The links to each part of the settings, the switches that have no page of their own, and passcodes.
Item {
    id: componentRoot
    required property Controller app
    property var v: componentRoot.app.view
    property var s: componentRoot.app.shop.view
    property string confirmingCode: ""
    readonly property bool addingCode: !!(componentRoot.v.newCode && componentRoot.v.newCode.title)
    readonly property string codesSignature: (componentRoot.v.codes || []).map(function(c) { return c.code }).join(",")
    onCodesSignatureChanged: componentRoot.confirmingCode = ""
    onAddingCodeChanged: if (componentRoot.addingCode) componentRoot.confirmingCode = ""
    onVisibleChanged: if (!componentRoot.visible) componentRoot.confirmingCode = ""
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: componentRoot.app
        admin: true
        section: true
        title: "Settings"
        backText: "Admin"
        onBack: componentRoot.app.go("admin_home")
    }
    Btn { x: 16; y: 72; width: 238; height: 56; text: "Sales tax: " + (componentRoot.v.taxSettings.enabled ? "on" : "off"); onTapped: componentRoot.app.go("tax") }
    Btn { x: 262; y: 72; width: 238; height: 56; text: "Staff"; onTapped: componentRoot.app.go("staff") }
    Btn { x: 16; y: 136; width: 238; height: 56; text: "Other payment methods"; onTapped: componentRoot.app.go("methods") }
    Btn { x: 262; y: 136; width: 238; height: 56; text: "Config export & import"; onTapped: componentRoot.app.go("config") }
    Btn { x: 16; y: 200; width: 238; height: 56; visible: !!componentRoot.v.hasHardware; text: "Printer, drawer and scale"; onTapped: componentRoot.app.go("devices") }
    Btn { x: 262; y: 200; width: 238; height: 56; visible: !!componentRoot.v.canBackUp; text: "Backups"; onTapped: componentRoot.app.go("backups") }

    Label { x: 16; y: 266; width: 484; text: "Weighing (when a scale is connected)" }
    Row {
        x: 16
        y: 288
        spacing: 8
        Btn {
            width: 238; height: 56; size: Theme.fontMd
            selected: !!(componentRoot.v.weighSettings && componentRoot.v.weighSettings.manualWeightAdmin)
            text: (componentRoot.v.weighSettings && componentRoot.v.weighSettings.manualWeightAdmin) ? "Manual weight: admin" : "Manual weight: anyone"
            onTapped: componentRoot.app.toggleManualWeightAdmin()
        }
        Btn {
            width: 238; height: 56; size: Theme.fontMd
            selected: !!(componentRoot.v.weighSettings && componentRoot.v.weighSettings.manualTareAdmin)
            text: (componentRoot.v.weighSettings && componentRoot.v.weighSettings.manualTareAdmin) ? "Manual tare: admin" : "Manual tare: anyone"
            onTapped: componentRoot.app.toggleManualTareAdmin()
        }
    }
    Label { x: 16; y: 354; width: 484; text: "Till passcodes" }
    Row {
        x: 16
        y: 376
        spacing: 8
        Btn {
            width: 238; height: 56; size: Theme.fontMd
            selected: !!componentRoot.v.customPasscode
            text: componentRoot.v.customPasscode ? "Custom amount passcode: yes" : "Custom amount passcode: no"
            onTapped: componentRoot.app.toggleCustomPasscode()
        }
        Btn {
            width: 238; height: 56; size: Theme.fontMd
            selected: !!componentRoot.v.drawerPasscode
            text: componentRoot.v.drawerPasscode ? "Cash drawer passcode: yes" : "Cash drawer passcode: no"
            onTapped: componentRoot.app.closing.toggleDrawerPasscode()
        }
    }
    Label { x: 16; y: 442; width: 484; text: "Cash rounding (smallest coin)" }
    Row {
        x: 16
        y: 464
        spacing: 8
        Btn { width: 156; height: 56; size: Theme.fontMd; selected: componentRoot.s.cashStep === 1; text: "Off (1\u00a2)"; onTapped: componentRoot.app.shop.setCashStep(1) }
        Btn { width: 156; height: 56; size: Theme.fontMd; selected: componentRoot.s.cashStep === 5; text: "5\u00a2"; onTapped: componentRoot.app.shop.setCashStep(5) }
        Btn { width: 156; height: 56; size: Theme.fontMd; selected: componentRoot.s.cashStep === 10; text: "10\u00a2"; onTapped: componentRoot.app.shop.setCashStep(10) }
    }
    Label { x: 16; y: 530; width: 484; text: "Default invoice payment terms" }
    Row {
        x: 16
        y: 552
        spacing: 8
        Repeater {
            model: componentRoot.s.terms || []
            Btn { required property var modelData; width: 115; height: 56; size: Theme.fontSm; selected: modelData.on; text: modelData.label; onTapped: componentRoot.app.shop.setDefaultInvoiceTerm(modelData.key) }
        }
    }
    Btn {
        objectName: "settingsShopBrandingBtn"
        x: 16
        y: 620
        width: 238
        height: 64
        text: "Shop & branding"
        note: "Identity, receipts, theme & logo"
        onTapped: componentRoot.app.go("shop")
    }
    Btn {
        x: 262
        y: 620
        width: 238
        height: 64
        text: componentRoot.v.promoCount ? "Promotions (" + componentRoot.v.promoCount + ")" : "Promotions"
        onTapped: componentRoot.app.go("promotions")
    }

    Flickable {
        id: rightList
        objectName: "settingsRightFlickable"
        x: 524
        y: 72
        width: 484
        height: 680
        visible: !componentRoot.addingCode
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        contentWidth: width
        contentHeight: rightColumn.implicitHeight
        property Item focusedItem: null
        readonly property real scrollbarGutter: Math.max(16, Math.ceil(rightScrollBar.width) + 4)
        onContentHeightChanged: {
            const maxY = Math.max(0, rightList.contentHeight - rightList.height)
            if (rightList.contentY > maxY) {
                rightList.contentY = maxY
            }
        }
        onContentYChanged: {
            if (rightList.focusedItem && !rightList.isItemVisible(rightList.focusedItem)) {
                rightList.focusedItem.focus = false
                rightList.focusedItem = null
            }
        }
        function isItemVisible(item: Item): bool {
            if (!item || !item.visible || !rightList.visible) return false
            const pos = item.mapToItem(rightList.contentItem, 0, 0)
            const top = pos.y
            const bottom = top + item.height
            return top >= rightList.contentY - 0.5 && bottom <= rightList.contentY + rightList.height + 0.5
        }
        function trackFocus(item: Item) {
            if (item.activeFocus) {
                rightList.focusedItem = item
                rightList.ensureVisible(item)
            } else if (rightList.focusedItem === item) {
                rightList.focusedItem = null
            }
        }
        function ensureVisible(item: Item) {
            if (!item || !rightList.visible) return
            const pos = item.mapToItem(rightList.contentItem, 0, 0)
            const top = pos.y
            const bottom = top + item.height
            const maxY = Math.max(0, rightList.contentHeight - rightList.height)
            if (top < rightList.contentY) {
                rightList.contentY = Math.max(0, Math.min(maxY, top))
            } else if (bottom > rightList.contentY + rightList.height) {
                rightList.contentY = Math.max(0, Math.min(maxY, bottom - rightList.height))
            }
        }
        Controls.ScrollBar.vertical: Controls.ScrollBar {
            id: rightScrollBar
            objectName: "settingsRightScrollBar"
            policy: rightList.contentHeight > rightList.height
                    ? Controls.ScrollBar.AlwaysOn
                    : Controls.ScrollBar.AlwaysOff
            implicitWidth: 10
            contentItem: Rectangle {
                implicitWidth: 6
                radius: width / 2
                color: rightScrollBar.pressed ? Theme.selected : Theme.border
            }
            background: Rectangle {
                implicitWidth: 10
                radius: width / 2
                color: Theme.surfaceMuted
            }
        }
        Column {
            id: rightColumn
            width: rightList.width - rightList.scrollbarGutter
            spacing: 8
            Label { width: rightColumn.width; text: "Admin passcodes" }
            Repeater {
                model: (componentRoot.v.people || []).filter(function(p) { return p.admin })
                Row {
                    id: delegateItem
                    required property var modelData
                    spacing: 8
                    Label { width: rightColumn.width - 128; height: 56; verticalAlignment: Text.AlignVCenter; elide: Text.ElideRight; text: delegateItem.modelData.name }
                    Btn {
                        id: passcodeBtn
                        width: 120
                        text: delegateItem.modelData.set ? "Change" : "Set"
                        onActiveFocusChanged: rightList.trackFocus(passcodeBtn)
                        onTapped: componentRoot.app.choosePasscode(delegateItem.modelData.name)
                    }
                }
            }
            Item { width: 1; height: 8 }
            Label { width: rightColumn.width; text: "Discount codes, 4 at most" }
            Repeater {
                model: componentRoot.v.codes
                Item {
                    id: codeRow
                    required property var modelData
                    readonly property bool confirming: componentRoot.confirmingCode === codeRow.modelData.code
                    width: rightColumn.width
                    height: Math.max(56, Math.ceil(codeLabel.implicitHeight))
                    Label {
                        id: codeLabel
                        objectName: "settingsDiscountCodeLabel"
                        x: 0
                        width: codeRow.confirming ? codeRow.width - 256 : codeRow.width - 128
                        height: codeRow.height
                        verticalAlignment: Text.AlignVCenter
                        wrapMode: Text.Wrap
                        elide: Text.ElideNone
                        text: codeRow.modelData.code + "  takes off " + codeRow.modelData.off
                    }
                    Btn {
                        id: removeBtn
                        x: codeRow.width - 120
                        width: 120
                        danger: true
                        visible: !codeRow.confirming
                        text: "Remove"
                        onActiveFocusChanged: rightList.trackFocus(removeBtn)
                        onKeyTapped: Qt.callLater(function() { if (keepBtn.visible) keepBtn.forceActiveFocus() })
                        onTapped: componentRoot.confirmingCode = codeRow.modelData.code
                    }
                    // Keep takes the exact place of Remove, so a double tap keeps the code.
                    Btn {
                        id: confirmBtn
                        x: codeRow.width - 248
                        width: 120
                        danger: true
                        selected: true
                        visible: codeRow.confirming
                        text: "Confirm"
                        onActiveFocusChanged: rightList.trackFocus(confirmBtn)
                        onTapped: {
                            if (!rightList.isItemVisible(confirmBtn)) {
                                rightList.ensureVisible(confirmBtn)
                                return
                            }
                            const code = codeRow.modelData.code
                            componentRoot.confirmingCode = ""
                            componentRoot.app.removeCode(code)
                        }
                    }
                    Btn {
                        id: keepBtn
                        x: codeRow.width - 120
                        width: 120
                        visible: codeRow.confirming
                        text: "Keep"
                        onActiveFocusChanged: rightList.trackFocus(keepBtn)
                        onKeyTapped: Qt.callLater(function() { if (removeBtn.visible) removeBtn.forceActiveFocus() })
                        onTapped: componentRoot.confirmingCode = ""
                    }
                }
            }
            Btn {
                id: addCodeBtn
                width: rightColumn.width
                text: "Add a code"
                visible: (componentRoot.v.codes || []).length < 4
                onActiveFocusChanged: rightList.trackFocus(addCodeBtn)
                onTapped: componentRoot.app.startCode()
            }
        }
    }
    Item {
        objectName: "settingsDiscountEntry"
        x: 524
        y: 72
        width: 484
        visible: componentRoot.addingCode
        Label { width: 484; wrapMode: Text.WordWrap; text: componentRoot.v.newCode.title || "" }
        DiscountEntry { app: componentRoot.app;
            y: 32
            keypadY: 140
            enteringValue: !!componentRoot.v.newCode.code
            byAmount: !!componentRoot.v.newCode.byAmount
            entry: componentRoot.v.entry || ""
        }
        Row {
            y: 508
            spacing: 8
            Btn { width: 160; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelCode() }
            Btn { width: 160; height: 72; primary: true; text: componentRoot.v.newCode.code ? "Save" : "Next"; enabled: componentRoot.v.entry !== ""; reason: componentRoot.v.newCode.code ? "Enter a value" : "Enter a code"; onTapped: componentRoot.app.saveCode() }
        }
    }
    Label { objectName: "settingsErrorLabel"; x: 16; y: 720; width: 484; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: componentRoot.v.message }
}
