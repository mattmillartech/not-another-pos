import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var a: v.admin
    property bool exporting: !!a.exportFiles
    property bool exportBusy: !!(a.exportFiles && a.exportFiles.busy)
    readonly property bool picturing: !exporting && !!a.pictures.open
    property bool removingPicture: false  // "Remove picture" was tapped and waits for an answer
    readonly property string shownKey: a.key || ""
    onShownKeyChanged: removingPicture = false
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: componentRoot.app
        admin: true
        section: true
        title: componentRoot.picturing ? "Product picture" : "Products"
        backText: a.groupEdit.open && !componentRoot.exporting ? "Groups"
            : componentRoot.exporting || componentRoot.picturing || a.picker.open || a.viewingHistory ? "Products" : "Admin"
        navEnabled: !componentRoot.exportBusy
        onBack: {
            if (componentRoot.exporting) componentRoot.app.adminExportCancel()
            else if (componentRoot.picturing) componentRoot.app.closePictures()
            else if (a.groupEdit.open) componentRoot.app.closeGroup()
            else if (a.picker.open) componentRoot.app.closePicker()
            else if (a.viewingHistory) componentRoot.app.closeStockHistory()
            else componentRoot.app.go("admin_home")
        }
    }
    Item {
        anchors.fill: parent
        visible: !componentRoot.exporting && !a.picker.open  // nothing shows round a list being chosen from
        Row {
            x: 8
            y: 64
            spacing: 6
            Btn {
                width: 96
                height: 54
                size: 14
                selected: a.search !== ""
                text: a.search ? "Search: " + a.search : "Search"
                onTapped: componentRoot.app.openAdminSearch()
            }
            Btn {
                width: 104
                height: 54
                size: 14
                selected: a.categoryFilter !== ""
                text: a.categoryFilter || "All categories"
                onTapped: componentRoot.app.openPicker("filter_category")
            }
            Btn {
                width: 94
                height: 54
                size: 14
                selected: a.groupFilter !== ""
                text: a.groupFilter || "All groups"
                onTapped: componentRoot.app.openPicker("filter_group")
            }
            Btn {
                objectName: "lowStockFilterBtn"
                width: 118
                height: 54
                size: 14
                warning: true
                selected: !!a.lowStockFilter
                text: "Low stock (" + (a.lowStockCount || 0) + ")"
                onTapped: componentRoot.app.toggleAdminLowStock()
            }
            Btn {
                width: 64
                height: 54
                size: 14
                enabled: a.filtered
                text: "Clear"
                onTapped: componentRoot.app.clearAdminFilters()
            }
        }
        Column {
            objectName: "adminProductList"
            x: 8
            y: 126
            spacing: 8
            Repeater {
                model: a.list
                Btn {
                    width: 500
                    height: 54
                    size: 17
                    selected: modelData.on
                    text: modelData.name
                    rightText: modelData.price
                    note: modelData.note
                    badgeText: modelData.badge || ""
                    badgeColor: modelData.outOfStock ? "#ffdad6" : "#ffdbcf"
                    badgeTextColor: modelData.outOfStock ? "#93000a" : "#7b2e10"
                    onTapped: componentRoot.app.pick(modelData.key)
                }
            }
        }
        Column {
            x: 8
            y: 216
            width: 500
            spacing: 16
            visible: a.list.length === 0
            Label {
                width: 500
                horizontalAlignment: Text.AlignHCenter
                color: Theme.textSubtle
                font.pixelSize: Theme.fontTitle
                text: "No matching products"
            }
            Btn {
                anchors.horizontalCenter: parent.horizontalCenter
                width: 200
                height: 56
                text: "Clear filters"
                onTapped: componentRoot.app.clearAdminFilters()
            }
        }
        Label {
            objectName: "adminErrorBanner"
            x: 8
            y: 562
            width: 500
            height: 60
            visible: !detail.busy && v.message !== ""
            wrapMode: Text.WordWrap
            maximumLineCount: 3
            elide: Text.ElideRight
            verticalAlignment: Text.AlignVCenter
            color: Theme.danger
            font.bold: true
            text: v.message
        }
        Row {
            objectName: "adminGlobalActions"
            x: 8
            y: 630
            spacing: 6
            visible: !detail.busy
            Btn { width: 116; height: 56; primary: true; size: 15; text: "New product"; onTapped: componentRoot.app.newProduct() }
            Btn { width: 72; height: 56; size: 15; text: "Groups"; onTapped: componentRoot.app.openPicker("groups") }
            Btn { width: 90; height: 56; size: 14; text: "Import CSV"; onTapped: componentRoot.app.go("import") }
            Btn { width: 110; height: 56; size: 14; text: "Export template"; onTapped: componentRoot.app.exportTemplate() }
            Btn { width: 88; height: 56; size: 14; text: "Export CSV"; onTapped: componentRoot.app.exportCatalog() }
        }
        Pager {
            objectName: "adminPager"
            x: 8
            y: 696
            buttonWidth: 160
            labelWidth: 164
            barHeight: 64
            page: a.page
            pages: a.pages
            onTurned: function(delta) { componentRoot.app.turnAdmin(delta) }
        }
        Item {
            x: 532
            y: 64
            width: 480
            height: 696
            property bool busy: a.pricing || !!a.editingCost || a.receiving || a.correcting || !!a.editingTare || !!a.editingThreshold || !!a.viewingHistory || !!a.attaching || !!a.marking || !!a.picker.open
            id: detail
            Label {
                visible: !a.viewingHistory
                width: 344
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
                font.pixelSize: Theme.fontHeading
                font.bold: true
                text: a.newName ? ("New: " + a.newName + (a.newBarcode ? " (" + a.newBarcode + ")" : "")) : a.attaching && !a.attachPicked ? "Pick a product on the left" : a.name
            }
            Btn { x: 360; width: 120; height: 52; visible: !detail.busy && !!a.key; text: "Rename"; onTapped: componentRoot.app.renameProduct() }

            // The picture stands with the product it belongs to.
            // "Keep picture" stands where "Remove picture" was, so a double tap keeps it.
            Image {
                y: 64; width: 56; height: 56
                source: a.picture || ""
                fillMode: Image.PreserveAspectFit
                visible: !detail.busy && !!a.key
            }
            Item {
                id: pictureRow
                readonly property bool asking: componentRoot.removingPicture && !!a.picture
                x: 64; y: 68; width: 416; height: 48
                visible: !detail.busy && !!a.key
                Btn {
                    width: 232; height: 48
                    visible: !pictureRow.asking
                    text: a.picture ? "Change picture" : "Add picture"
                    onTapped: { componentRoot.removingPicture = false; componentRoot.app.openPictures() }
                }
                Btn {
                    x: 240; width: 176; height: 48; size: Theme.fontMd
                    visible: !!a.picture && !pictureRow.asking
                    text: "Remove picture"
                    onTapped: componentRoot.removingPicture = true
                }
                Btn {
                    width: 232; height: 48; size: Theme.fontMd; danger: true; selected: true
                    visible: pictureRow.asking
                    text: "Remove the picture"
                    onTapped: { componentRoot.removingPicture = false; componentRoot.app.removePicture() }
                }
                Btn {
                    x: 240; width: 176; height: 48; size: Theme.fontMd
                    visible: pictureRow.asking
                    text: "Keep picture"
                    onTapped: componentRoot.removingPicture = false
                }
            }

            Column {
                y: 128
                width: 480
                spacing: 8
                visible: !detail.busy && !!a.key

                Rectangle {
                    objectName: "pricingVisibilityCard"
                    width: 480
                    height: pricingCardCol.implicitHeight + 16
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Column {
                        id: pricingCardCol
                        x: 10
                        y: 8
                        width: 460
                        spacing: 6
                        Label {
                            height: 18
                            verticalAlignment: Text.AlignVCenter
                            font.pixelSize: 13
                            font.bold: true
                            font.capitalization: Font.AllUppercase
                            font.letterSpacing: 0.6
                            color: Theme.textMuted
                            text: "Pricing & visibility"
                        }
                        Row {
                            spacing: 8
                            Btn { width: 148; height: 48; size: 20; text: a.price; onTapped: componentRoot.app.editPrice() }
                            Btn { width: 148; height: 48; size: 16; text: "Cost: " + (a.cost || "none"); onTapped: componentRoot.app.editCost() }
                            Btn { width: 148; height: 48; enabled: a.taxOn; reason: "Turn on in Settings"; text: a.taxOn ? a.taxChoice : "Tax is off"; onTapped: componentRoot.app.cycleTax() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: 226; height: 48; size: 16; text: "Category: " + a.category; onTapped: componentRoot.app.openPicker("category") }
                            Btn { width: 226; height: 48; selected: a.weighed; text: a.weighed ? "Sold by weight: yes" : "Sold by weight: no"; onTapped: componentRoot.app.toggleWeighed() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: 226; height: 48; enabled: a.marks.length > 0; selected: a.marks.some(function(mark) { return mark.on }); text: a.marksText; onTapped: componentRoot.app.openMarks() }
                            Btn { width: 226; height: 48; selected: !a.hidden; text: a.hidden ? "Hidden from sale screen" : "On the sale screen"; onTapped: componentRoot.app.toggleHidden() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: 226; height: 48; selected: a.favourite; text: a.favourite ? "Pinned to Favourites" : "Pin to Favourites"; onTapped: componentRoot.app.toggleFavourite() }
                            Btn { width: 109; height: 48; enabled: a.canMoveFavouriteUp; text: "Earlier"; onTapped: componentRoot.app.moveFavourite(-1) }
                            Btn { width: 109; height: 48; enabled: a.canMoveFavouriteDown; text: "Later"; onTapped: componentRoot.app.moveFavourite(1) }
                        }
                    }
                }

                Rectangle {
                    objectName: "catalogueStockCard"
                    width: 480
                    height: stockCardCol.implicitHeight + 16
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Column {
                        id: stockCardCol
                        x: 10
                        y: 8
                        width: 460
                        spacing: 6
                        Label {
                            height: 18
                            verticalAlignment: Text.AlignVCenter
                            font.pixelSize: 13
                            font.bold: true
                            font.capitalization: Font.AllUppercase
                            font.letterSpacing: 0.6
                            color: Theme.textMuted
                            text: "Catalogue & stock"
                        }
                        Row {
                            spacing: 8
                            Btn { width: 226; height: 48; selected: a.counted; text: a.counted ? "Count stock: on" : "Count stock: off"; onTapped: componentRoot.app.toggleCounted() }
                            Btn { width: 226; height: 48; size: 16; text: "Barcode: " + (a.barcode || "none"); onTapped: componentRoot.app.editBarcode() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: a.weighed ? 148 : 226; height: 48; size: 16; text: "Group: " + (a.groupName || "none"); onTapped: componentRoot.app.openPicker("group") }
                            Btn { width: a.weighed ? 148 : 226; height: 48; size: 16; text: "Option: " + (a.sizeLabel || "none"); onTapped: componentRoot.app.editSize() }
                            Btn { width: 148; height: 48; size: 16; visible: !!a.weighed; text: "Default tare: " + (a.tareText || "none"); onTapped: componentRoot.app.editTare() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: a.counted ? 320 : 460; height: 48; size: 16; text: "Supplier: " + (a.supplier || "none"); onTapped: componentRoot.app.openPicker("supplier") }
                            Btn {
                                objectName: "stockHistoryBtn"
                                width: 132; height: 48; size: 15; visible: a.counted
                                text: "In stock: " + a.stock
                                onTapped: { componentRoot.removingPicture = false; componentRoot.app.openStockHistory() }
                            }
                        }
                        Row {
                            spacing: 8
                            visible: a.counted
                            Btn { width: 226; height: 48; text: "Receive stock"; onTapped: componentRoot.app.startReceive() }
                            Btn { width: 226; height: 48; text: "Correct count"; onTapped: componentRoot.app.startCorrection() }
                        }
                    }
                }
            }
            Label { x: 0; y: 644; width: 480; height: 48; visible: !detail.busy && v.adminNotice !== ""; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; color: Theme.primary; font.bold: true; font.pixelSize: Theme.fontBodySm; text: v.adminNotice }

            Column {
                y: 72
                width: 480
                spacing: 16
                visible: !!a.attaching
                Label { width: 480; font.pixelSize: Theme.fontTitle; text: "Scanned code " + a.attaching }
                Label {
                    width: 480
                    wrapMode: Text.WordWrap
                    color: Theme.textMuted
                    text: !a.attachPicked ? "Its barcode will be this code from then on."
                        : a.barcode ? "Its barcode is " + a.barcode + " now. This one will replace it, and the old one stops working."
                        : "It has no barcode yet."
                }
                Row {
                    spacing: 8
                    Btn { width: 328; height: 72; primary: true; text: a.attachPicked ? "Save as its barcode" : "Pick a product first"; enabled: !!a.attachPicked; onTapped: componentRoot.app.saveAttached() }
                    Btn { width: 144; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelAttach() }
                }
                Message { app: componentRoot.app; width: 480 }
            }

            Column {
                y: 64
                spacing: 8
                visible: !!a.marking
                Label { width: 480; wrapMode: Text.WordWrap; text: "Which of these may pay for it? Tap another product to go on to it." }
                Repeater {
                    model: a.marking ? a.marks : []
                    Btn { width: 480; height: 48; selected: modelData.on; text: modelData.name + (modelData.on ? ": yes" : ": no"); onTapped: componentRoot.app.markProduct(modelData.key) }
                }
                Btn { width: 480; height: 56; primary: true; text: "Done"; onTapped: componentRoot.app.closeMarks() }
                Label { width: 480; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: v.message }
            }

            Item {
                y: 64
                width: 480
                height: 560
                visible: detail.busy && !a.correcting && !a.attaching && !a.marking && !a.viewingHistory && !a.picker.open
                Label {
                    font.pixelSize: Theme.fontH2
                    text: a.editingThreshold
                        ? "Low alert" + (a.unit ? " (" + a.unit + ")" : "") + ": " + (v.entry || "off")
                        : a.editingTare
                            ? "Default tare (" + (a.unit || "") + "): " + (v.entry || "0")
                            : a.receiving
                                ? "Receive " + (v.entry || "0") + (a.unit ? " " + a.unit : "")
                                : a.editingCost
                                    ? "Unit cost $" + (v.entry || "0")
                                    : "Price $" + (v.entry || "0")
                }
                Keypad { app: componentRoot.app; y: 52; keyHeight: 64 }
                Btn {
                    visible: !a.editingThreshold
                    y: 348; width: a.editingCost ? 204 : 328; height: 64; primary: true
                    text: a.editingTare ? "Save tare" : a.receiving ? "Receive stock" : a.editingCost ? "Save cost" : "Save price"
                    enabled: a.editingTare ? v.entry !== "" : a.receiving ? v.entry !== "" : a.editingCost ? !!a.canSaveCost : !!a.canSavePrice
                    reason: a.editingTare ? "Enter a tare" : a.receiving ? "Enter a quantity" : a.editingCost ? "Enter a cost" : (a.priceHint ? "Price must be over $0" : "Enter a price")
                    onTapped: a.editingTare ? componentRoot.app.saveTare() : a.receiving ? componentRoot.app.saveReceive() : a.editingCost ? componentRoot.app.saveCost() : componentRoot.app.savePrice()
                }
                Btn {
                    x: 212; y: 348; width: 128; height: 64
                    visible: !!a.editingCost
                    enabled: a.cost !== ""
                    text: "Clear cost"
                    onTapped: componentRoot.app.clearCost()
                }
                Btn {
                    visible: !a.editingThreshold
                    x: a.editingCost ? 348 : 336; y: 348; width: a.editingCost ? 116 : 128; height: 64; text: "Cancel"; onTapped: componentRoot.app.pick(a.key)
                }
                Btn {
                    visible: !!a.editingThreshold
                    y: 348; width: 212; height: 64; primary: true
                    text: "Save alert"
                    enabled: v.entry !== ""
                    reason: "Enter a threshold"
                    onTapped: componentRoot.app.saveThreshold()
                }
                Btn {
                    visible: !!a.editingThreshold
                    x: 220; y: 348; width: 120; height: 64
                    text: "Clear alert"
                    enabled: a.threshold !== "" || v.entry !== ""
                    onTapped: componentRoot.app.clearThreshold()
                }
                Btn {
                    visible: !!a.editingThreshold
                    x: 348; y: 348; width: 116; height: 64
                    text: "Cancel"
                    onTapped: componentRoot.app.pick(a.key)
                }
                Label { y: 424; width: 464; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: v.message || (a.pricing ? (a.priceHint || "") : a.editingCost ? (a.costHint || "") : "") }
            }

            Item {
                objectName: "stockHistoryPanel"
                y: 0
                width: 480
                height: 620
                visible: !!a.viewingHistory
                Label {
                    x: 0; y: 0; width: 360
                    font.pixelSize: 22; font.bold: true
                    maximumLineCount: 1; elide: Text.ElideRight
                    text: a.name
                }
                Label {
                    x: 0; y: 28; width: 360
                    font.pixelSize: 14; color: "#43474e"
                    maximumLineCount: 1; elide: Text.ElideRight
                    text: "In stock: " + a.stock + (a.unit ? " " + a.unit : "") + "  \u00b7  Low alert: " + (a.threshold || "off")
                }
                Btn { x: 368; y: 0; width: 112; height: 48; size: 16; text: "Edit alert"; onTapped: componentRoot.app.editThreshold() }

                Rectangle {
                    x: 0; y: 60; width: 480; height: 488
                    radius: 10; color: "#ffffff"; border.color: "#c4c6cf"
                    clip: true
                    Rectangle {
                        x: 1; y: 1; width: 478; height: 38; radius: 9
                        color: "#f0f4f8"
                        Label { x: 10; y: 0; width: 106; height: 38; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; font.bold: true; color: "#43474e"; text: "Date/Time" }
                        Label { x: 120; y: 0; width: 76; height: 38; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; font.bold: true; color: "#43474e"; text: "Type" }
                        Label { x: 200; y: 0; width: 58; height: 38; verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight; font.pixelSize: 13; font.bold: true; color: "#43474e"; text: "Change" }
                        Label { x: 264; y: 0; width: 58; height: 38; verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight; font.pixelSize: 13; font.bold: true; color: "#43474e"; text: "Balance" }
                        Label { x: 332; y: 0; width: 138; height: 38; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; font.bold: true; color: "#43474e"; text: "Note" }
                    }
                    Rectangle { x: 1; y: 39; width: 478; height: 1; color: "#c4c6cf" }
                    Column {
                        objectName: "stockHistoryRows"
                        x: 1; y: 40; width: 478
                        Repeater {
                            model: a.history ? a.history.rows : []
                            Item {
                                width: 478; height: 63
                                Label { x: 10; y: 0; width: 106; height: 62; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; color: "#171c1f"; elide: Text.ElideRight; text: modelData.at }
                                Label { x: 120; y: 0; width: 76; height: 62; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; color: "#171c1f"; elide: Text.ElideRight; text: modelData.kind }
                                Label {
                                    x: 200; y: 0; width: 58; height: 62
                                    verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight
                                    font.pixelSize: 14; font.bold: true
                                    color: modelData.positive ? "#09522f" : modelData.negative ? "#ba1a1a" : "#171c1f"
                                    text: modelData.delta
                                }
                                Label { x: 264; y: 0; width: 58; height: 62; verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight; font.pixelSize: 13; color: "#171c1f"; text: modelData.balance }
                                Label {
                                    x: 332; y: 4; width: 138; height: 54
                                    verticalAlignment: Text.AlignVCenter
                                    wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight
                                    font.pixelSize: 13; color: "#43474e"
                                    text: modelData.note
                                }
                                Rectangle { x: 0; y: 62; width: 478; height: 1; color: "#dfe3e7" }
                            }
                        }
                    }
                    Label {
                        anchors.centerIn: parent
                        visible: !a.history || a.history.rows.length === 0
                        font.pixelSize: 18; color: "#5b6670"
                        text: "No stock movements yet"
                    }
                }

                Btn {
                    x: 0; y: 560; width: 100; height: 52; size: 16
                    text: "Older"
                    enabled: !!a.history && a.history.page + 1 < a.history.pages
                    onTapped: componentRoot.app.turnStockHistory(1)
                }
                Btn {
                    x: 108; y: 560; width: 100; height: 52; size: 16
                    text: "Newer"
                    enabled: !!a.history && a.history.page > 0
                    onTapped: componentRoot.app.turnStockHistory(-1)
                }
                Label {
                    x: 212; y: 560; width: 94; height: 52
                    horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                    font.pixelSize: 13; color: "#43474e"
                    text: a.history ? ("Page " + (a.history.page + 1) + " of " + a.history.pages) : "Page 1 of 1"
                }
                Btn {
                    x: 312; y: 560; width: 168; height: 52; primary: true; size: 16
                    text: "Receive stock"
                    onTapped: componentRoot.app.startReceive()
                }
            }

            Item {
                y: 64
                width: 480
                height: 560
                visible: a.correcting
                Label { font.pixelSize: Theme.fontH2; font.bold: true; text: "New count: " + (v.entry || "0") + (a.unit ? " " + a.unit : "") }
                Row {
                    y: 40
                    spacing: 6
                    Grid {
                        columns: 2
                        spacing: 6
                        Repeater {
                            model: a.correctionReasons
                            Btn {
                                width: 152; height: 48; size: 16
                                selected: a.correctionReason === modelData
                                text: modelData
                                onTapped: componentRoot.app.setCorrectionReason(modelData)
                            }
                        }
                    }
                    Btn {
                        width: 156; height: 102; size: 16
                        text: "Type reason"
                        onTapped: componentRoot.app.editCorrectionReason()
                    }
                }
                Label {
                    y: 150
                    width: 472
                    elide: Text.ElideRight
                    color: a.correctionReason ? Theme.textPrimary : Theme.danger
                    text: a.correctionReason ? "Reason: " + a.correctionReason : "Choose or type a reason (required)"
                }
                Keypad { app: componentRoot.app; y: 180; keyHeight: 54 }
                Btn {
                    y: 432; width: 328; height: 60; primary: true
                    text: "Save count"
                    enabled: v.entry !== "" && !!a.correctionReason
                    reason: !a.correctionReason ? "Choose a reason" : "Enter a count"
                    onTapped: componentRoot.app.saveCorrection()
                }
                Btn { x: 336; y: 432; width: 128; height: 60; text: "Cancel"; onTapped: componentRoot.app.pick(a.key) }
                Label { y: 500; width: 464; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: v.message }
            }
        }
        PicturePicker { app: componentRoot.app;
            y: 56
            width: 1024
            height: 712
            z: 2
            visible: !!a.pictures.open
            pictures: a.pictures
            productName: a.name
            message: v.message
        }
    }
    ChoicePicker { app: componentRoot.app; p: a.picker || ({}); visible: !componentRoot.exporting && !!p.open && !a.groupEdit.open }
    GroupEditor { app: componentRoot.app; g: a.groupEdit || ({}); visible: !componentRoot.exporting && !!g.open }

    // ----- where to save exported CSV -----
    Item {
        y: 120
        visible: componentRoot.exporting
        Label {
            x: 16; y: -48; width: 992; font.pixelSize: Theme.fontTitle; font.bold: true
            text: a.exportKind === "template" ? "Where should the template be saved?" : "Where should the catalogue be saved?"
        }
        FolderList {
            x: 8
            f: a.exportFiles || ({})
            empty: a.exportKind === "template"
                ? "No folders in here. The template can still be saved here."
                : "No folders in here. The catalogue can still be saved here."
            onUp: componentRoot.app.adminExportUp()
            onPicked: function(path) { componentRoot.app.adminExportBrowse(path) }
            onRoot: function(path) { componentRoot.app.adminExportBrowse(path) }
            onTurned: function(delta) { componentRoot.app.adminExportFolderTurn(delta) }
        }
        Column {
            x: 624
            width: 392
            spacing: 16
            Label { width: 392; font.bold: true; text: "File" }
            Label { width: 392; wrapMode: Text.WrapAnywhere; text: a.exportFileName || "" }
            Label {
                width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted
                text: a.exportKind === "template"
                    ? "A starter CSV file with example columns and rows."
                    : "If there is one of that name already, this one gets a number and nothing is replaced."
            }
            Label { width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "The file is not encrypted: anyone who has it can read it." }
            Label { width: 392; wrapMode: Text.WordWrap; font.bold: true; color: Theme.danger; text: a.exportFiles ? a.exportFiles.error : "" }
        }
        Btn { x: 624; y: 392; width: 392; height: 64; text: "Cancel"; enabled: !componentRoot.exportBusy; onTapped: componentRoot.app.adminExportCancel() }
        Btn { x: 624; y: 480; width: 392; height: 64; primary: true; text: "Save here"; enabled: !componentRoot.exportBusy; onTapped: componentRoot.app.adminExportSaveHere() }
    }

    // Busy overlay while off-UI-thread work runs
    Rectangle {
        anchors.fill: parent
        z: 3
        visible: componentRoot.exportBusy
        color: Theme.scrimBusy
        MouseArea { anchors.fill: parent }
        Rectangle {
            anchors.centerIn: parent
            width: 420; height: 120; radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.selected
            border.width: 2
            Label {
                anchors.centerIn: parent
                font.pixelSize: Theme.fontTitle
                font.bold: true
                text: (a.exportFiles && a.exportFiles.busyText) || "Working..."
            }
        }
    }
}
