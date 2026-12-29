import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.sell
    property var w: componentRoot.app.weighing  // follows the scale without redrawing the rest
    Header { app: componentRoot.app; title: v.shop + "  \u00b7  " + v.clerk; bannerCenter: v.offerPayouts ? 396 : 452; bannerRight: v.offerPayouts ? 472 : 584 }
    Btn { x: 480; y: 4; width: 104; height: 48; size: 17; visible: !!v.offerPayouts; text: "Payouts"; onTapped: componentRoot.app.go("payouts") }
    Btn { x: 592; y: 4; width: 112; height: 48; size: 17; primary: v.parkedOpen; text: v.parkedCount > 0 ? "Parked (" + v.parkedCount + ")" : "Parked"; onTapped: componentRoot.app.toggleParked() }
    Btn { x: 712; y: 4; width: 84; height: 48; size: 17; text: "Drawer"; onTapped: componentRoot.app.openDrawer("no_sale") }
    Btn { x: 804; y: 4; width: 116; height: 48; size: 17; text: "Switch clerk"; onTapped: componentRoot.app.go("start") }
    Btn { x: 928; y: 4; width: 88; height: 48; size: 17; text: v.agentPending ? "Admin (" + v.agentPending + ")" : "Admin"; onTapped: componentRoot.app.go("admin_home") }

    Column {
        x: 8
        y: 64
        spacing: 5
        visible: !v.weigh.name && !v.discount.mode && !v.custom.open && !v.parkedOpen && !v.sizes.open && !(v.sellCustomer && v.sellCustomer.open) && !v.taxExemptPanel.open && !(v.giftCardSell && v.giftCardSell.open)
        Row {
            spacing: 8
            Rectangle {
                id: scanPill
                objectName: "scanStatusPill"
                readonly property bool showIcon: false  // too narrow for one beside the customer button
                width: 172; height: 56; radius: Theme.radiusMd
                color: v.scannerProblem ? Theme.warningSurface : scanPillArea.pressed ? Theme.surfacePressed : Theme.surface
                border.color: v.scannerProblem ? Theme.warningBorder : Theme.border
                Row {
                    visible: scanPill.showIcon
                    x: 12
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 1
                    Repeater {
                        model: [2, 1, 3, 1, 2, 1, 1, 3, 1, 2]
                        Rectangle {
                            width: modelData
                            height: 22
                            color: Theme.textSubtle
                        }
                    }
                }
                Label {
                    x: 10; width: 152
                    anchors.verticalCenter: parent.verticalCenter
                    wrapMode: v.search ? Text.NoWrap : Text.WordWrap
                    maximumLineCount: 2
                    font.pixelSize: Theme.fontBodySm
                    font.bold: !!v.scannerProblem
                    color: v.scannerProblem ? Theme.warningText : Theme.textSubtle
                    text: v.scannerProblem || (v.search ? "Found: " + v.search : "Scan a barcode or tap an item")
                }
                MouseArea {
                    id: scanPillArea
                    anchors.fill: parent
                    enabled: !v.scannerProblem && !v.search && !v.frozen
                    onClicked: componentRoot.app.openSearch()
                }
            }
            Btn {
                width: 96
                height: 56
                size: 16
                selected: v.search !== ""
                text: v.search ? "Show all" : "Search"
                enabled: !v.frozen || v.search !== ""
                reason: "Payment taken"
                onTapped: v.search ? componentRoot.app.clearSearch() : componentRoot.app.openSearch()
            }
            Btn {
                objectName: "sellCustomerBtn"
                width: 132
                height: 56
                size: 16
                selected: !!(v.customerName)
                text: v.customerName ? v.customerName : "Customer"
                enabled: !v.frozen
                reason: "Payment taken"
                onTapped: componentRoot.app.openSellCustomer()
            }
            Btn {
                width: 176
                height: 56
                size: 16
                text: "Custom amount"
                enabled: !v.frozen
                reason: "Payment taken"
                onTapped: componentRoot.app.openCustomAmount()
            }
        }
        Row {
            spacing: 8
            Repeater {
                model: v.categories
                Btn {
                    width: 113; height: 56; size: 17; text: modelData
                    selected: !v.search && v.category === modelData
                    onTapped: componentRoot.app.category(modelData)
                }
            }
            Btn { visible: v.moreCategories !== ""; width: 113; height: 56; size: 17; text: v.moreCategories; onTapped: componentRoot.app.turnCategories(1) }
        }
        Item {
            id: productGridContainer
            objectName: "productGridContainer"
            z: 1
            width: 600
            height: 464
            Grid {
                columns: 4
                spacing: 8
                Repeater {
                    model: v.tiles
                    Rectangle {
                        width: 144; height: 110; radius: Theme.radiusMd
                        color: area.pressed ? Theme.surfacePressed : Theme.surface
                        border.color: Theme.border
                        // With a picture the stock sits on its corner, so the picture stays large.
                        Image {
                            x: 4; y: 4; width: 136; height: 60
                            source: modelData.picture || ""
                            fillMode: Image.PreserveAspectFit
                        }
                        Text {
                            textFormat: Text.PlainText
                            x: 6; y: modelData.picture ? 65 : 6
                            width: 132; height: modelData.picture ? 20 : 54
                            text: modelData.name
                            font.pixelSize: modelData.picture ? Theme.fontBodySm : Theme.fontBody
                            font.bold: true
                            color: Theme.textPrimary
                            wrapMode: modelData.picture ? Text.NoWrap : Text.WordWrap
                            maximumLineCount: modelData.picture ? 1 : 2
                            elide: Text.ElideRight
                            horizontalAlignment: Text.AlignHCenter
                        }
                        Label {
                            x: 6; y: modelData.picture ? 86 : 62; width: 132
                            horizontalAlignment: Text.AlignHCenter
                            fontSizeMode: Text.HorizontalFit; minimumPixelSize: 12
                            font.pixelSize: modelData.picture ? Theme.fontMd : Theme.fontBody
                            text: modelData.price
                        }
                        Rectangle {
                            visible: !modelData.picture && !!modelData.lowStock && !!modelData.left
                            anchors.horizontalCenter: parent.horizontalCenter
                            y: 84; width: Math.min(lowText.implicitWidth + 14, 132); height: 22; radius: 11
                            color: "#ffdbcf"
                            border.color: "#ffb59c"
                            Label { id: lowText; anchors.centerIn: parent; font.pixelSize: 13; font.bold: true; color: "#7b2e10"; text: modelData.left || "" }
                        }
                        Label {
                            visible: !modelData.picture && !modelData.lowStock
                            y: 86; width: 144; horizontalAlignment: Text.AlignHCenter; font.pixelSize: Theme.fontMd
                            font.bold: modelData.left === "0 left"
                            color: modelData.left === "0 left" ? Theme.danger : Theme.textMuted
                            text: modelData.left
                        }
                        Rectangle {
                            visible: !!modelData.picture && !!modelData.left
                            x: 140 - width; y: 4; width: corner.implicitWidth + 8; height: 18; radius: Theme.radiusSm
                            color: modelData.lowStock ? "#ffdbcf" : Theme.surface
                            border.color: modelData.left === "0 left" ? Theme.danger : modelData.lowStock ? "#ffb59c" : Theme.border
                            Label {
                                id: corner; anchors.centerIn: parent; font.pixelSize: 13
                                font.bold: modelData.left === "0 left" || !!modelData.lowStock
                                color: modelData.left === "0 left" ? Theme.danger : modelData.lowStock ? "#7b2e10" : Theme.textMuted
                                text: modelData.left || ""
                            }
                        }
                        MouseArea { id: area; anchors.fill: parent; onClicked: componentRoot.app.tap(modelData.key) }
                    }
                }
            }
            Label {
                anchors.centerIn: parent
                visible: !v.unknownCode && v.tiles.length === 0
                color: Theme.textSubtle
                font.pixelSize: Theme.fontTitle
                text: "No matching products"
            }
            Timer {
                id: dismissGuard
                objectName: "dismissGuard"
                interval: Qt.styleHints.mouseDoubleClickInterval
                repeat: false
            }
            // Swallow rapid follow-up taps after Dismiss so a double-tap cannot hit a product tile.
            MouseArea {
                anchors.fill: parent
                visible: dismissGuard.running && !v.unknownCode
                z: 3
            }
            Rectangle {
                objectName: "unknownCodeScrim"
                anchors.fill: parent
                radius: Theme.radiusMd
                color: Theme.scrimModal
                visible: !!v.unknownCode
                z: 2
                MouseArea { anchors.fill: parent }
                Rectangle {
                    objectName: "unknownCodeCard"
                    anchors.centerIn: parent
                    width: 440
                    height: unknownCardContent.implicitHeight + 40
                    radius: Theme.radiusLg
                    color: Theme.surface
                    border.color: Theme.selected
                    border.width: 2
                    Column {
                        id: unknownCardContent
                        x: 20
                        y: 20
                        width: parent.width - 40
                        spacing: 0
                        Label {
                            width: parent.width
                            font.pixelSize: Theme.fontTitle
                            font.bold: true
                            wrapMode: Text.WrapAnywhere
                            maximumLineCount: 2
                            elide: Text.ElideRight
                            text: "Unknown code: " + (v.unknownCode || "")
                        }
                        Item { width: 1; height: Theme.spaceSm }
                        Label {
                            width: parent.width
                            font.pixelSize: Theme.fontBodySm
                            color: Theme.textMuted
                            wrapMode: Text.WordWrap
                            maximumLineCount: 3
                            text: "No product has this code. Dismiss to keep selling, or use an admin passcode to save it."
                        }
                        Item { width: 1; height: Theme.spaceLg }
                        Btn {
                            objectName: "unknownDismissBtn"
                            width: parent.width
                            height: 64
                            size: Theme.fontBody
                            primary: true
                            text: "Dismiss"
                            onTapped: {
                                dismissGuard.restart()
                                componentRoot.app.dismissUnknownCode()
                            }
                        }
                        Item { width: 1; height: Theme.spaceLg }
                        Rectangle {
                            width: parent.width
                            height: 1
                            color: Theme.divider
                        }
                        Item { width: 1; height: Theme.spaceMd }
                        Label {
                            width: parent.width
                            font.pixelSize: Theme.fontSm
                            color: Theme.textSubtle
                            text: "Admin actions (passcode required)"
                        }
                        Item { width: 1; height: Theme.spaceSm }
                        Row {
                            spacing: Theme.spaceMd
                            Btn {
                                objectName: "unknownAddProductBtn"
                                width: 194
                                height: 56
                                size: Theme.fontBodySm
                                text: "Add new product"
                                onTapped: componentRoot.app.addUnknownProduct()
                            }
                            Btn {
                                objectName: "unknownAssignProductBtn"
                                width: 194
                                height: 56
                                size: Theme.fontBodySm
                                text: "Assign to product"
                                onTapped: componentRoot.app.attachUnknownCode()
                            }
                        }
                    }
                }
            }
        }
        Pager { page: v.page; pages: v.pages; barHeight: 48; onTurned: function(delta) { componentRoot.app.turnPage(delta) } }
        Message { objectName: "sellMessage"; app: componentRoot.app; width: 600; height: 60; font.pixelSize: Theme.fontMd; maximumLineCount: 3 }
    }

    Item {
        id: sizePicker
        property var s: v.sizes
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!s.open && !v.weigh.name && !v.discount.mode && !v.custom.open && !v.parkedOpen && !(v.sellCustomer && v.sellCustomer.open) && !v.taxExemptPanel.open
        Label {
            x: 0
            y: 0
            width: 472
            font.pixelSize: Theme.fontH2
            font.bold: true
            elide: Text.ElideRight
            text: sizePicker.s.group || ""
        }
        Label {
            x: 0
            y: 34
            width: 472
            font.pixelSize: Theme.fontMd
            color: Theme.textMuted
            text: "Choose one"
        }
        Btn {
            x: 480
            y: 0
            width: 120
            height: 52
            text: "Back"
            onTapped: componentRoot.app.closeSizes()
        }
        Grid {
            y: 68
            columns: 2
            spacing: 8
            Repeater {
                model: sizePicker.s.options || []
                Rectangle {
                    width: 296
                    height: 120
                    radius: Theme.radiusLg
                    color: sizeArea.pressed ? Theme.surfacePressed : Theme.surface
                    border.color: Theme.border
                    Label {
                        x: 12
                        y: 6
                        width: 272
                        height: 52
                        horizontalAlignment: Text.AlignHCenter
                        verticalAlignment: Text.AlignVCenter
                        font.pixelSize: Theme.fontLg
                        fontSizeMode: Text.Fit
                        minimumPixelSize: 14
                        font.bold: true
                        color: Theme.textPrimary
                        wrapMode: Text.WordWrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                        text: modelData.label
                    }
                    Label {
                        x: 12
                        y: 60
                        width: 272
                        horizontalAlignment: Text.AlignHCenter
                        font.pixelSize: Theme.fontBody
                        color: Theme.textPrimary
                        text: modelData.price
                    }
                    Label {
                        x: 12
                        y: 90
                        width: 272
                        horizontalAlignment: Text.AlignHCenter
                        font.pixelSize: Theme.fontBodySm
                        font.bold: modelData.left === "0 left" || !!modelData.lowStock
                        color: modelData.left === "0 left" ? Theme.danger : modelData.lowStock ? "#9a4525" : Theme.textMuted
                        text: modelData.left
                    }
                    MouseArea {
                        id: sizeArea
                        anchors.fill: parent
                        onClicked: componentRoot.app.chooseSize(modelData.key)
                    }
                }
            }
        }
        Pager {
            y: 584
            visible: (sizePicker.s.pages || 1) > 1
            page: sizePicker.s.page || 0
            pages: sizePicker.s.pages || 1
            barHeight: 56
            onTurned: function(delta) { componentRoot.app.turnSizes(delta) }
        }
        Label {
            y: 656
            width: 600
            visible: !v.message
            font.pixelSize: Theme.fontBodySm
            color: Theme.textSubtle
            text: "Or scan its barcode to add it directly."
        }
        Message { app: componentRoot.app;
            y: 648
            width: 600
            height: 48
            visible: !!v.message
            font.pixelSize: Theme.fontMd
            maximumLineCount: 2
        }
    }

    Item {
        id: sellCustomerPanel
        property var sc: v.sellCustomer || ({})
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!sc.open && !v.weigh.name && !v.discount.mode && !v.custom.open && !v.parkedOpen && !v.sizes.open

        // ----- Pick an active customer -----
        Item {
            anchors.fill: parent
            visible: !sellCustomerPanel.sc.creating
            Label {
                x: 0
                y: 8
                width: 344
                font.pixelSize: Theme.fontH2
                font.bold: true
                text: "Customer"
            }
            Btn {
                objectName: "sellCustomerNewBtn"
                x: 352
                y: 0
                width: 148
                height: 52
                size: 16
                text: "New customer"
                onTapped: componentRoot.app.sellCustomerStartNew()
            }
            Btn {
                objectName: "sellCustomerBackBtn"
                x: 508
                y: 0
                width: 92
                height: 52
                size: 16
                text: "Back"
                onTapped: componentRoot.app.closeSellCustomer()
            }
            Row {
                y: 60
                spacing: 8
                Btn {
                    objectName: "sellCustomerSearchBtn"
                    width: 280
                    height: 52
                    size: 16
                    selected: !!(sellCustomerPanel.sc.query)
                    text: sellCustomerPanel.sc.query ? sellCustomerPanel.sc.query : "Search customers"
                    onTapped: componentRoot.app.sellCustomerSearch()
                }
                Btn {
                    width: 140
                    height: 52
                    size: 16
                    enabled: !!(sellCustomerPanel.sc.query)
                    text: "Clear search"
                    onTapped: componentRoot.app.sellCustomerClearSearch()
                }
                Btn {
                    objectName: "sellCustomerClearBtn"
                    width: 164
                    height: 52
                    size: 16
                    enabled: !!(v.customerName)
                    text: "Remove customer"
                    onTapped: componentRoot.app.sellCustomerClear()
                }
            }
            Column {
                y: 120
                spacing: 8
                Repeater {
                    model: sellCustomerPanel.sc.rows || []
                    ListRow {
                        objectName: "sellCustomerRow_" + modelData.id
                        width: 600
                        height: 74
                        selected: !!modelData.on
                        onTapped: componentRoot.app.sellCustomerPick(modelData.id)
                        Label {
                            x: 16
                            anchors.verticalCenter: parent.verticalCenter
                            width: 568
                            font.pixelSize: Theme.fontBody
                            font.bold: true
                            elide: Text.ElideRight
                            color: Theme.textPrimary
                            text: modelData.name || ""
                        }
                    }
                }
            }
            Label {
                y: 144
                width: 600
                visible: (sellCustomerPanel.sc.rows || []).length === 0
                wrapMode: Text.WordWrap
                color: Theme.textMuted
                text: sellCustomerPanel.sc.query ? "No matching active customers." : "No active customers yet. Tap New customer to add one."
            }
            Pager {
                y: 616
                barHeight: 52
                page: sellCustomerPanel.sc.page || 0
                pages: sellCustomerPanel.sc.pages || 1
                onTurned: function(delta) { componentRoot.app.sellCustomerTurn(delta) }
            }
        }

        // ----- Quick-create a customer without leaving checkout -----
        Item {
            anchors.fill: parent
            visible: !!sellCustomerPanel.sc.creating
            Label {
                x: 0
                y: 8
                width: 600
                font.pixelSize: Theme.fontH2
                font.bold: true
                text: "New customer"
            }
            Column {
                y: 60
                spacing: 12
                Btn {
                    objectName: "sellCustomerNewNameBtn"
                    width: 600
                    height: 64
                    selected: !!(sellCustomerPanel.sc.newName)
                    text: sellCustomerPanel.sc.newName ? "Name: " + sellCustomerPanel.sc.newName : "Name (required)"
                    onTapped: componentRoot.app.sellCustomerNewField("name")
                }
                Btn {
                    objectName: "sellCustomerNewPhoneBtn"
                    width: 600
                    height: 64
                    selected: !!(sellCustomerPanel.sc.newPhone)
                    text: sellCustomerPanel.sc.newPhone ? "Phone: " + sellCustomerPanel.sc.newPhone : "Phone (optional)"
                    onTapped: componentRoot.app.sellCustomerNewField("phone")
                }
                Btn {
                    objectName: "sellCustomerNewEmailBtn"
                    width: 600
                    height: 64
                    selected: !!(sellCustomerPanel.sc.newEmail)
                    text: sellCustomerPanel.sc.newEmail ? "Email: " + sellCustomerPanel.sc.newEmail : "Email (optional)"
                    onTapped: componentRoot.app.sellCustomerNewField("email")
                }
                Btn {
                    objectName: "sellCustomerNewNoteBtn"
                    width: 600
                    height: 64
                    selected: !!(sellCustomerPanel.sc.newNote)
                    text: sellCustomerPanel.sc.newNote ? "Note: " + sellCustomerPanel.sc.newNote : "Note (optional)"
                    onTapped: componentRoot.app.sellCustomerNewField("note")
                }
            }
            Message {
                app: componentRoot.app
                y: 364
                width: 600
                height: 52
                font.pixelSize: Theme.fontMd
                maximumLineCount: 2
            }
            Row {
                y: 428
                spacing: 12
                Btn {
                    width: 180
                    height: 64
                    text: "Cancel"
                    onTapped: componentRoot.app.sellCustomerCancelNew()
                }
                Btn {
                    objectName: "sellCustomerSaveNewBtn"
                    width: 408
                    height: 64
                    primary: true
                    enabled: !!(sellCustomerPanel.sc.newName)
                    text: "Save & attach"
                    onTapped: componentRoot.app.sellCustomerSaveNew()
                }
            }
        }
    }

    Item {
        id: off
        property var d: v.discount
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!d.mode
        Label { width: 600; font.pixelSize: Theme.fontH2; font.bold: true; text: off.d.title || "" }
        Label {
            y: 40; width: 600; color: Theme.textMuted
            text: off.d.mode === "staff"
                ? (off.d.current ? "Now " + off.d.current + (off.d.hint ? " \u00b7 " + off.d.hint : "") : (off.d.hint || ""))
                : off.d.current ? "Now " + off.d.current : (off.d.hint || "")
        }
        DiscountEntry { app: componentRoot.app;
            y: 80
            width: 600
            enteringValue: off.d.mode === "admin" || off.d.mode === "staff"
            chooseKind: off.d.mode === "admin"
            byAmount: !!off.d.byAmount
            line: !!off.d.line
            kind: off.d.kind || ""
            unit: off.d.unit || ""
            entry: off.d.mode === "code" ? (off.d.dots || "") : (v.entry || "")
        }
        Label {
            x: 288; y: 144; width: 312; height: 72
            horizontalAlignment: Text.AlignRight
            verticalAlignment: Text.AlignVCenter
            wrapMode: Text.WordWrap
            font.pixelSize: off.d.error ? Theme.fontLg : Theme.fontTitle
            fontSizeMode: Text.Fit
            minimumPixelSize: Theme.fontSm
            font.bold: !!off.d.error
            color: off.d.error ? Theme.danger : Theme.textPrimary
            text: off.d.error || off.d.preview || ""
        }
        Row {
            y: 560
            spacing: 8
            Btn {
                width: off.d.mode === "admin" ? 240 : (off.d.mode === "code" && !off.d.canUseStaff) ? 160 : 144
                height: 72
                text: "Cancel"
                onTapped: componentRoot.app.closeDiscount()
            }
            Btn {
                width: off.d.mode === "admin" ? 352 : (off.d.mode === "code" && !off.d.canUseStaff) ? 240 : 144
                height: 72; primary: true; text: "Apply"
                enabled: off.d.mode === "code" ? !!off.d.dots : !!off.d.preview
                reason: off.d.mode === "code" ? "Enter a code" : (off.d.reason || "Enter a value")
                onTapped: off.d.mode === "code" ? componentRoot.app.applyCode() : componentRoot.app.applyDiscount()
            }
            Btn {
                width: (off.d.mode === "code" && !off.d.canUseStaff) ? 184 : 144
                height: 72
                visible: off.d.mode !== "admin"
                text: "Ask admin"
                onTapped: componentRoot.app.adminDiscount()
            }
            Btn {
                width: 144
                height: 72
                visible: off.d.mode === "staff"
                text: "Use code"
                onTapped: componentRoot.app.discountCode()
            }
            Btn {
                width: 144
                height: 72
                visible: off.d.mode === "code" && !!off.d.canUseStaff
                text: "Staff discount"
                onTapped: componentRoot.app.discountStaff()
            }
        }
        Btn { y: 640; width: 328; height: 48; visible: !!off.d.removable; danger: true; text: "Remove the discount"; onTapped: componentRoot.app.removeDiscount() }
        Label { x: 340; y: 640; width: 260; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: v.message }
    }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!w.name

        // Piece quantity replacement panel
        Item {
            anchors.fill: parent
            visible: !w.weighed
            Label { width: 600; font.pixelSize: Theme.fontH2; font.bold: true; text: w.name || "" }
            Label { y: 40; width: w.discount ? 232 : 600; elide: Text.ElideRight; text: w.price || "" }
            Label { x: 240; y: 40; width: 360; horizontalAlignment: Text.AlignRight; wrapMode: Text.WordWrap; color: Theme.textMuted; visible: !!w.discount; text: "Line discount: " + (w.discount || "") }
            Label { y: 84; text: w.help || "" }
            Label {
                y: 120
                width: 332
                font.pixelSize: Theme.fontDisplayLg
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: Theme.fontTitle
                text: (v.entry || "0") + " " + (w.unit || "")
            }
            Label { x: 340; y: 132; width: 260; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontDisplaySm; text: w.total || "" }
            Keypad { app: componentRoot.app; x: 136; y: 200; allowDecimal: !!w.allowDecimal }
            Row {
                y: 528
                spacing: 8
                Btn { width: 240; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelEntry() }
                Btn { width: 352; height: 72; primary: true; text: w.action || "Add"; enabled: !!w.valid; reason: v.entry === "" ? "Enter a quantity" : w.allowDecimal ? "Above zero required" : "Whole number required"; onTapped: componentRoot.app.acceptEntry() }
            }
            Label {
                y: 604
                width: 600
                height: 40
                verticalAlignment: Text.AlignVCenter
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                fontSizeMode: Text.Fit
                minimumPixelSize: Theme.fontSm
                color: Theme.danger
                font.bold: true
                text: v.message || (v.entry ? w.blocked || "" : "")
            }
            Row {
                y: 648
                spacing: 8
                Btn {
                    objectName: "entryNoteBtn"
                    width: (w.canToggleTax || w.saleTaxExempt) ? 140 : 180
                    height: 48
                    size: Theme.fontMd
                    visible: w.noteLine >= 0
                    text: "Note"
                    onTapped: componentRoot.app.editLineNote(w.noteLine)
                }
                Btn {
                    width: (w.canToggleTax || w.saleTaxExempt) ? 222 : 412
                    height: 48
                    size: Theme.fontMd
                    visible: !!w.replacing
                    text: "Discount item"
                    onTapped: componentRoot.app.openLineDiscount()
                }
                Btn {
                    width: 222
                    height: 48
                    size: Theme.fontMd
                    visible: !!w.replacing && (!!w.canToggleTax || !!w.saleTaxExempt)
                    selected: !!w.taxExempt
                    enabled: !!w.canToggleTax
                    reason: w.saleTaxExempt ? "Sale is exempt" : ""
                    text: w.taxExempt ? "Tax exempt: on" : "Tax exempt"
                    onTapped: componentRoot.app.toggleLineTaxExempt()
                }
            }
        }

        // Weighed product panel (live scale + manual gross + preset/live/manual tare)
        Item {
            anchors.fill: parent
            visible: !!w.weighed
            Label { width: 420; elide: Text.ElideRight; font.pixelSize: Theme.fontHeading; font.bold: true; text: w.name || "" }
            Label { x: 428; y: 6; width: 172; horizontalAlignment: Text.AlignRight; color: Theme.textMuted; text: w.price || "" }

            Rectangle {
                y: 38
                width: 600
                height: 82
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle
                Column {
                    x: 12; y: 10; width: 140; spacing: 4
                    Label { font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Gross" }
                    Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: w.grossText || "" }
                }
                Column {
                    x: 156; y: 10; width: 176; spacing: 4
                    Label { font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Tare (" + (w.tareSource || "None") + ")" }
                    Label { font.pixelSize: Theme.fontTitle; font.bold: true; text: w.tareText || "" }
                }
                Column {
                    x: 336; y: 10; width: 132; spacing: 4
                    Label { font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Net" }
                    Label { font.pixelSize: Theme.fontHeading; font.bold: true; text: w.netText || "" }
                }
                Column {
                    x: 472; y: 10; width: 116; spacing: 4
                    Label { width: 116; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: "Total" }
                    Label { width: 116; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontHeading; font.bold: true; text: w.total || "" }
                }
            }

            Row {
                y: 128
                spacing: 8
                Btn {
                    visible: !!w.scaleConnected
                    width: 112; height: 52; size: 18
                    text: "Tare"
                    enabled: !!w.canTare
                    reason: "Wait for scale"
                    onTapped: componentRoot.app.captureTare()
                }
                Btn {
                    width: w.scaleConnected ? 136 : 192; height: 52; size: 18
                    selected: !!w.enteringTare
                    text: "Type tare"
                    onTapped: componentRoot.app.startTypeTare()
                }
                Btn {
                    width: w.scaleConnected ? 136 : 192; height: 52; size: 18
                    text: "Clear tare"
                    enabled: !!w.hasTare
                    reason: "No tare set"
                    onTapped: componentRoot.app.clearTare()
                }
                Btn {
                    visible: !!w.scaleConnected
                    width: 192; height: 52; size: 18
                    text: w.mode === "scale" ? "Type weight" : "Use scale"
                    onTapped: w.mode === "scale" ? componentRoot.app.useManualWeight() : componentRoot.app.useScaleWeight()
                }
            }

            Label { y: 188; width: 600; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: w.help || "" }
            Row {
                y: 648
                spacing: 8
                Btn {
                    objectName: "weighedNoteBtn"
                    width: w.discount ? ((w.canToggleTax || w.saleTaxExempt) ? 104 : 132) : ((w.canToggleTax || w.saleTaxExempt) ? 140 : 180)
                    height: 48
                    size: Theme.fontMd
                    visible: w.noteLine >= 0
                    text: "Note"
                    onTapped: componentRoot.app.editLineNote(w.noteLine)
                }
                Btn {
                    width: w.discount ? ((w.canToggleTax || w.saleTaxExempt) ? 156 : 200) : ((w.canToggleTax || w.saleTaxExempt) ? 222 : 412)
                    height: 48
                    size: Theme.fontMd
                    visible: !!w.replacing
                    text: "Discount item"
                    onTapped: componentRoot.app.openLineDiscount()
                }
                Btn {
                    width: w.discount ? 164 : 222
                    height: 48
                    size: Theme.fontMd
                    visible: !!w.replacing && (!!w.canToggleTax || !!w.saleTaxExempt)
                    selected: !!w.taxExempt
                    enabled: !!w.canToggleTax
                    reason: w.saleTaxExempt ? "Sale is exempt" : ""
                    text: w.taxExempt ? "Tax exempt: on" : "Tax exempt"
                    onTapped: componentRoot.app.toggleLineTaxExempt()
                }
            }
            Label {
                x: (w.canToggleTax || w.saleTaxExempt) ? 448 : 348
                y: 661
                width: (w.canToggleTax || w.saleTaxExempt) ? 152 : 252
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 12
                color: Theme.textMuted
                visible: !!w.discount
                text: "Line discount: " + (w.discount || "")
            }

            // Live scale mode
            Item {
                y: 220
                width: 600
                height: 460
                visible: w.mode === "scale" && !w.enteringTare
                Rectangle {
                    width: 600; height: 156; radius: Theme.radiusMd; color: Theme.surface; border.color: Theme.border
                    Label { x: 16; y: 16; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Net weight (live scale)" }
                    Label { x: 16; y: 44; font.pixelSize: Theme.fontDisplayLg; font.bold: true; text: w.netText || "" }
                    Label { x: 16; y: 112; width: 568; font.pixelSize: Theme.fontMd; color: Theme.textMuted; text: "Gross " + (w.grossText || "") + "  \u2212  Tare " + (w.tareText || "") + " (" + (w.tareSource || "None") + ")" }
                    Label { anchors.right: parent.right; anchors.rightMargin: 16; y: 48; font.pixelSize: Theme.fontDisplaySm; font.bold: true; text: w.total || "" }
                }
                Btn { y: 172; width: 148; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelEntry() }
                Btn { x: 156; y: 172; width: 220; height: 72; primary: true; text: w.action || "Add"; enabled: !!w.valid; onTapped: componentRoot.app.acceptEntry() }
                Label { x: 388; y: 172; width: 212; height: 72; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: v.message || w.blocked || "" }
            }

            // Manual weight or manual tare keypad
            Item {
                y: 220
                width: 600
                height: 460
                visible: w.mode === "manual" || !!w.enteringTare
                Label {
                    width: 232
                    font.pixelSize: Theme.fontDisplaySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 22
                    font.bold: true
                    text: (w.enteringTare ? "Tare: " : "Gross: ") + (v.entry || "0") + " " + (w.unit || "")
                }
                Label {
                    x: 240; y: 0; width: 360; height: 52
                    horizontalAlignment: Text.AlignRight
                    verticalAlignment: Text.AlignVCenter
                    wrapMode: Text.WordWrap
                    maximumLineCount: 3
                    fontSizeMode: Text.Fit
                    minimumPixelSize: Theme.fontSm
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.danger
                    font.bold: true
                    text: v.message || (!w.enteringTare && w.blocked) || ""
                }
                Rectangle {
                    objectName: "scaleOfflineWarning"
                    visible: !!w.scaleOffline
                    x: 344
                    y: 56
                    width: 256
                    height: Math.min(280, Math.max(104, offlineCol.implicitHeight + 24))
                    radius: Theme.radiusMd
                    color: Theme.dangerSurface
                    border.color: Theme.danger
                    border.width: 2
                    Column {
                        id: offlineCol
                        x: 12
                        y: 12
                        width: parent.width - 24
                        spacing: 6
                        Label {
                            width: parent.width
                            font.pixelSize: Theme.fontBody
                            font.bold: true
                            color: Theme.danger
                            text: "Scale offline"
                        }
                        Label {
                            width: parent.width
                            wrapMode: Text.WordWrap
                            font.pixelSize: Theme.fontBodySm
                            color: Theme.textPrimary
                            text: w.scaleWarning || ""
                        }
                    }
                }
                // Centred, unless the offline warning needs the right side.
                Keypad { app: componentRoot.app; x: w.scaleOffline ? 0 : 136; y: 56; keyHeight: 64 }
                Row {
                    y: 348
                    spacing: 8
                    Btn {
                        width: 240; height: 72
                        text: "Cancel"
                        onTapped: w.enteringTare ? componentRoot.app.cancelTare() : componentRoot.app.cancelEntry()
                    }
                    Btn {
                        width: 352; height: 72; primary: true
                        text: w.enteringTare ? "Set tare" : (w.action || "Add")
                        enabled: w.enteringTare ? !!w.tareEntryValid : !!w.valid
                        onTapped: w.enteringTare ? componentRoot.app.acceptTare() : componentRoot.app.acceptEntry()
                    }
                }
            }
        }
    }

    Item {
        id: customPanel
        property var c: v.custom
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!c.open
        Label { width: 600; font.pixelSize: Theme.fontH2; font.bold: true; text: "Custom amount" }
        Row {
            y: 44
            spacing: 8
            Rectangle {
                width: 424; height: 48; radius: Theme.radiusMd; color: Theme.surface; border.color: Theme.border
                Label {
                    x: 16; width: 392; anchors.verticalCenter: parent.verticalCenter
                    color: customPanel.c.hasLabel ? Theme.textPrimary : Theme.textSubtle
                    text: customPanel.c.label || "Custom amount"
                }
            }
            Btn { width: 168; height: 48; text: "Label"; onTapped: componentRoot.app.editCustomLabel() }
        }
        Label { y: 108; width: 336; font.pixelSize: Theme.fontDisplayLg; text: "$" + (v.entry || "0") }
        Label { x: 344; y: 120; width: 256; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontDisplaySm; visible: !!customPanel.c.showTotal; text: customPanel.c.total || "" }
        Label { x: 344; y: 112; width: 256; horizontalAlignment: Text.AlignRight; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: customPanel.c.problem || "" }
        Keypad { app: componentRoot.app; x: 136; y: 184 }
        Btn {
            x: 472; y: 184; width: 128; height: 72
            visible: !!customPanel.c.taxEnabled
            selected: !!customPanel.c.taxOn
            text: customPanel.c.taxText || "Tax"
            onTapped: componentRoot.app.toggleCustomTax()
        }
        Label {
            x: 472; y: 268; width: 128; wrapMode: Text.WordWrap; color: Theme.textMuted
            visible: !!customPanel.c.taxEnabled
            text: customPanel.c.taxNote || ""
        }
        Row {
            y: 520
            spacing: 8
            Btn { width: 240; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelCustomAmount() }
            Btn { width: 352; height: 72; primary: true; text: customPanel.c.action || "Add"; enabled: !!customPanel.c.valid; reason: customPanel.c.problem ? "Check amount" : "Enter an amount"; onTapped: componentRoot.app.acceptCustomAmount() }
        }
        Label { y: 604; width: 600; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: v.message }
    }

    Item {
        x: 8
        y: 64
        width: 600
        height: 696
        visible: v.parkedOpen
        Label { y: 10; width: 460; font.pixelSize: Theme.fontH2; font.bold: true; text: "Parked baskets" }
        Btn { x: 472; y: 0; width: 128; height: 56; text: "Back"; onTapped: componentRoot.app.closeParked() }
        Item {
            y: 64
            width: 600
            height: 528
            Label {
                visible: v.parkedCount === 0
                anchors.centerIn: parent
                color: Theme.textSubtle
                font.pixelSize: Theme.fontTitle
                text: "No parked baskets"
            }
            Column {
                spacing: 8
                Repeater {
                    model: v.parked
                    Rectangle {
                        id: held
                        property bool confirming: modelData.confirming
                        width: 600
                        height: 126
                        radius: Theme.radiusMd
                        color: Theme.surface
                        border.color: modelData.earlier ? Theme.danger : Theme.borderSubtle
                        Label { x: 12; y: 2; width: 560 - heldTotal.width; font.pixelSize: Theme.fontBody; font.bold: true; text: modelData.label }
                        Label { id: heldTotal; anchors.right: parent.right; anchors.rightMargin: 12; y: 2; font.pixelSize: Theme.fontLg; font.bold: true; text: modelData.total }
                        Label { x: 12; y: 25; width: 576; font.pixelSize: Theme.fontSm; color: modelData.earlier ? Theme.danger : Theme.textMuted; text: modelData.meta }
                        Label { x: 12; y: 41; width: 576 - heldWarnings.width - 12; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: modelData.discounts }
                        Label { id: heldWarnings; anchors.right: parent.right; anchors.rightMargin: 12; y: 41; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.danger; text: modelData.warnings }
                        Row {
                            visible: !held.confirming
                            x: 12
                            y: 59
                            spacing: 8
                            Btn { width: 240; height: 64; primary: true; text: "Resume"; enabled: !v.frozen; reason: "Payment taken"; onTapped: componentRoot.app.resumeParked(modelData.id) }
                            Btn { width: 152; height: 64; text: "Note"; onTapped: componentRoot.app.editParkedNote(modelData.id) }
                            Btn { width: 168; height: 64; danger: true; text: "Discard"; onTapped: componentRoot.app.askDiscardParked(modelData.id) }
                        }
                        // Keep it takes the place of Discard, so a double tap discards nothing.
                        Row {
                            visible: held.confirming
                            x: 12
                            y: 59
                            spacing: 8
                            Label { width: 240; height: 64; verticalAlignment: Text.AlignVCenter; font.bold: true; text: "Discard this basket?" }
                            Btn { width: 152; height: 64; danger: true; text: "Discard it"; onTapped: componentRoot.app.confirmDiscardParked(modelData.id) }
                            Btn { width: 168; height: 64; text: "Keep it"; onTapped: componentRoot.app.cancelDiscardParked() }
                        }
                    }
                }
            }
        }
        Pager { y: 600; page: v.parkedPage; pages: v.parkedPages; onTurned: function(delta) { componentRoot.app.turnParked(delta) } }
        Message { app: componentRoot.app; y: 664; width: 600; height: 32; wrapMode: Text.NoWrap }
    }

    Item {
        id: taxExemptPanel
        property var te: v.taxExemptPanel
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!te.open
        Label { width: 600; font.pixelSize: Theme.fontH2; font.bold: true; text: "Tax exemption" }
        Label { y: 36; width: 600; font.pixelSize: Theme.fontBodySm; color: Theme.textMuted; text: taxExemptPanel.te.subtitle || "Remove sales tax for this sale without changing till settings." }
        Label { y: 74; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textMuted; text: "REASON" }
        Grid {
            y: 98
            columns: 2
            spacing: 8
            Btn {
                width: 296
                height: 58
                size: Theme.fontMd
                text: (taxExemptPanel.te.reasons || [])[0] || "Charity / non-profit"
                selected: taxExemptPanel.te.reason === text
                onTapped: componentRoot.app.selectTaxExemptReason(text)
            }
            Btn {
                width: 296
                height: 58
                size: Theme.fontMd
                text: (taxExemptPanel.te.reasons || [])[1] || "School / government"
                selected: taxExemptPanel.te.reason === text
                onTapped: componentRoot.app.selectTaxExemptReason(text)
            }
            Btn {
                width: 296
                height: 58
                size: Theme.fontMd
                text: (taxExemptPanel.te.reasons || [])[2] || "Reseller"
                selected: taxExemptPanel.te.reason === text
                onTapped: componentRoot.app.selectTaxExemptReason(text)
            }
            Btn {
                width: 296
                height: 58
                size: Theme.fontMd
                text: (taxExemptPanel.te.reasons || [])[3] || "Agricultural"
                selected: taxExemptPanel.te.reason === text
                onTapped: componentRoot.app.selectTaxExemptReason(text)
            }
        }
        Btn {
            y: 230
            width: 600
            height: 58
            size: Theme.fontMd
            text: (taxExemptPanel.te.reasons || [])[4] || "Other"
            selected: taxExemptPanel.te.reason === text
            onTapped: componentRoot.app.selectTaxExemptReason(text)
        }
        Label { y: 306; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textMuted; text: "CERTIFICATE / ID (optional)" }
        Row {
            y: 330
            spacing: 8
            Rectangle {
                width: 452
                height: 52
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.border
                Label {
                    x: 14
                    width: 424
                    anchors.verticalCenter: parent.verticalCenter
                    font.pixelSize: Theme.fontMd
                    color: taxExemptPanel.te.ref ? Theme.textPrimary : Theme.textSubtle
                    text: taxExemptPanel.te.ref || "None"
                }
            }
            Btn {
                width: 140
                height: 52
                size: Theme.fontMd
                text: "Type ID"
                onTapped: componentRoot.app.editTaxExemptRef()
            }
        }
        Rectangle {
            y: 400
            width: 600
            height: 84
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            Row {
                x: 16
                y: 16
                spacing: 6
                Label {
                    font.pixelSize: Theme.fontMd
                    color: Theme.textSecondary
                    text: "Tax removed:"
                }
                Label {
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    color: taxExemptPanel.te.hasRemoved ? Theme.danger : Theme.textMuted
                    text: taxExemptPanel.te.removed || "$0.00"
                }
            }
            Label {
                x: 16
                y: 46
                font.pixelSize: Theme.fontSm
                color: Theme.textMuted
                text: "Down from " + (taxExemptPanel.te.before || "$0.00")
            }
            Label {
                anchors.right: parent.right
                anchors.rightMargin: 16
                y: 14
                font.pixelSize: Theme.fontXs
                font.bold: true
                color: Theme.textMuted
                text: "NEW TOTAL"
            }
            Label {
                anchors.right: parent.right
                anchors.rightMargin: 16
                y: 34
                font.pixelSize: Theme.fontH2
                font.bold: true
                color: Theme.textPrimary
                text: taxExemptPanel.te.after || "$0.00"
            }
        }
        Label {
            id: taxExemptMessage
            y: 492
            width: 600
            visible: !!v.message
            wrapMode: Text.WordWrap
            color: Theme.danger
            font.bold: true
            text: v.message
        }
        Row {
            y: taxExemptMessage.visible ? 492 + taxExemptMessage.height + 12 : 500
            spacing: 8
            Btn {
                width: taxExemptPanel.te.active ? 194 : 240
                height: 68
                text: "Cancel"
                onTapped: componentRoot.app.closeTaxExempt()
            }
            Btn {
                width: taxExemptPanel.te.active ? 196 : 352
                height: 68
                primary: true
                text: "Apply tax-exempt"
                enabled: !!taxExemptPanel.te.canApply
                reason: "Pick a reason"
                onTapped: componentRoot.app.applyTaxExempt()
            }
            Btn {
                width: 194
                height: 68
                visible: !!taxExemptPanel.te.active
                danger: true
                text: "Restore tax"
                enabled: !!taxExemptPanel.te.active
                reason: "Not exempt"
                onTapped: componentRoot.app.clearTaxExempt()
            }
        }
    }

    // Gift card sell / reload panel
    Item {
        id: gcSellPanel
        objectName: "sellGiftCardPanel"
        x: 8
        y: 64
        width: 600
        height: 696
        visible: !!(v.giftCardSell && v.giftCardSell.open)
        property var card: v.giftCardSell || ({})

        Row {
            spacing: 8
            Btn {
                width: 296; height: 52; size: 18
                selected: gcSellPanel.card.action === "issue"
                text: "New gift card"
                onTapped: componentRoot.app.giftCardSellMode("issue")
            }
            Btn {
                width: 296; height: 52; size: 18
                selected: gcSellPanel.card.action === "reload"
                text: "Reload existing card"
                onTapped: componentRoot.app.giftCardSellMode("reload")
            }
        }

        Row {
            y: 64
            spacing: 8
            Rectangle {
                width: gcSellPanel.card.action === "reload" ? 488 : 376
                height: 64
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle
                Label { x: 14; y: 8; font.pixelSize: Theme.fontXs; font.bold: true; color: Theme.textMuted; text: "GIFT CARD CODE" }
                Label {
                    x: 14; y: 28; width: parent.width - 28; elide: Text.ElideRight
                    font.pixelSize: Theme.fontHeading; font.bold: true
                    color: gcSellPanel.card.code ? Theme.textPrimary : Theme.textSubtle
                    text: gcSellPanel.card.code || "Scan or enter card code"
                }
            }
            Btn {
                width: 104; height: 64; size: 15
                text: "Enter code"
                onTapped: componentRoot.app.giftCardSellEnterCode()
            }
            Btn {
                visible: gcSellPanel.card.action !== "reload"
                width: 104; height: 64; size: 15
                text: "New code"
                onTapped: componentRoot.app.giftCardSellNewCode()
            }
        }

        Column {
            y: 140
            width: 264
            spacing: 10
            Rectangle {
                width: 264; height: 112; radius: Theme.radiusMd
                color: Theme.surface; border.color: Theme.borderSubtle
                Label { x: 14; y: 12; font.pixelSize: Theme.fontXs; font.bold: true; color: Theme.textMuted; text: "AMOUNT TO LOAD" }
                Label {
                    x: 14; y: 34; width: 236
                    font.pixelSize: Theme.fontDisplaySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: Theme.fontBody
                    font.bold: true
                    text: gcSellPanel.card.amount || "$0.00"
                }
                Label {
                    x: 14; y: 82; width: 236; elide: Text.ElideRight
                    font.pixelSize: Theme.fontSm; color: Theme.primary
                    text: gcSellPanel.card.existing ? ("Current: " + gcSellPanel.card.existingBalance + (gcSellPanel.card.newBalance ? " \u2192 " + gcSellPanel.card.newBalance : "")) : "Tax-exempt at purchase"
                }
            }
            Grid {
                columns: 2; spacing: 8
                Repeater {
                    model: [1000, 2500, 5000, 10000]
                    Btn {
                        width: 128; height: 56; size: 20
                        text: "$" + (modelData / 100)
                        onTapped: componentRoot.app.giftCardSellQuick(modelData)
                    }
                }
            }
            Label {
                width: 264; wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.danger
                text: gcSellPanel.card.problem || v.message || ""
            }
        }

        Keypad { app: componentRoot.app; x: 272; y: 140 }

        Row {
            y: 472
            spacing: 8
            Btn { width: 156; height: 64; text: "Cancel"; onTapped: componentRoot.app.cancelGiftCardSell() }
            Btn {
                objectName: "sellGiftCardAddBtn"
                width: 436; height: 64; primary: true; size: 22
                enabled: !!(gcSellPanel.card.ready)
                reason: gcSellPanel.card.problem ? "Check code or amount" : "Enter an amount"
                text: gcSellPanel.card.buttonText || "Add gift card"
                onTapped: componentRoot.app.acceptGiftCardSell()
            }
        }
    }

    Cart { app: componentRoot.app; x: 616; y: 64 }

    ModalOverlay {
        visible: !!v.notice.title
        dialogWidth: 720
        // One height for every page, so that Next stays where it is.
        dialogHeight: 164 + (v.notice.pages > 1 ? 376 : noticeLines.height)
        Label { x: 24; y: 16; width: 672; font.pixelSize: Theme.fontHeading; font.bold: true; text: v.notice.title || "" }
        Column {
            id: noticeLines
            x: 24
            y: 56
            spacing: Theme.spaceSm
            Repeater {
                model: v.notice.lines || []
                Label { width: 672; wrapMode: Text.WordWrap; maximumLineCount: 2; text: modelData }
            }
        }
        Pager {
            x: 24
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 104
            visible: v.notice.pages > 1
            page: v.notice.page || 0
            pages: v.notice.pages || 1
            buttonWidth: 216
            labelWidth: 224
            onTurned: function(delta) { componentRoot.app.turnNotice(delta) }
        }
        Btn { x: 24; anchors.bottom: parent.bottom; anchors.bottomMargin: 16; width: 328; height: 72; text: "Hold it again"; onTapped: componentRoot.app.answerNotice(false) }
        Btn { x: 368; anchors.bottom: parent.bottom; anchors.bottomMargin: 16; width: 328; height: 72; primary: true; text: v.notice.action || ""; onTapped: componentRoot.app.answerNotice(true) }
    }

    ModalOverlay {
        visible: v.ask !== ""
        dialogWidth: 520
        dialogHeight: 240
        Label {
            x: 24
            y: 24
            width: 472
            wrapMode: Text.WordWrap
            maximumLineCount: 3
            font.pixelSize: Theme.fontHeading
            text: "The count says there is not enough " + v.ask + "."
        }
        Btn { x: 24; y: 144; width: 228; height: 72; text: "Don't add it"; onTapped: componentRoot.app.answer(false) }
        Btn { x: 268; y: 144; width: 228; height: 72; primary: true; text: "Sell anyway"; onTapped: componentRoot.app.answer(true) }
    }
}
