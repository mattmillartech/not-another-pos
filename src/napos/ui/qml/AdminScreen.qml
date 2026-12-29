pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: componentRoot
    required property Controller app
    property var v: componentRoot.app.view
    property var a: componentRoot.app.admin
    readonly property var pic: a.pictures || ({})
    readonly property var grp: a.groupEdit || ({})
    readonly property var pkr: a.picker || ({})
    readonly property var deliv: a.delivery || ({})
    property bool exporting: !!a.exportFiles
    property bool exportBusy: !!(a.exportFiles && a.exportFiles.busy)
    readonly property bool delivering: !exporting && !!deliv.open
    readonly property bool deliveryDone: delivering && !!deliv.done
    readonly property bool picturing: !exporting && !delivering && componentRoot.a.activePanel === "pictures"
    property bool removingPicture: false  // "Remove picture" was tapped and waits for an answer
    readonly property string shownKey: a.key || ""
    onShownKeyChanged: removingPicture = false
    // So does anything that takes the buttons away: the question must not be waiting when they come back.
    readonly property bool away: detail.busy || picturing || exporting || delivering || !!grp.open || !!v.naming.title || !!a.bulkMode
    onAwayChanged: if (away) removingPicture = false
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: componentRoot.app
        admin: true
        section: true
        title: componentRoot.delivering ? "Receive delivery" : componentRoot.picturing ? "Product picture" : "Products"
        backText: componentRoot.deliveryDone ? ""
            : componentRoot.grp.open && !componentRoot.exporting ? "Groups"
            : componentRoot.delivering && componentRoot.a.activePanel === "picker" ? "Receive delivery"
            : componentRoot.delivering ? "Products"
            : componentRoot.exporting || componentRoot.picturing || componentRoot.a.activePanel === "picker" || componentRoot.a.activePanel === "history" || !!componentRoot.a.bulkMode ? "Products" : "Admin"
        navEnabled: !componentRoot.exportBusy
        onBack: {
            if (componentRoot.exporting) componentRoot.app.adminExportCancel()
            else if (componentRoot.grp.open) componentRoot.app.closeGroup()
            else if (componentRoot.a.activePanel === "picker") componentRoot.app.closePicker()
            else if (componentRoot.delivering) componentRoot.app.closeDelivery()
            else if (componentRoot.picturing) componentRoot.app.closePictures()
            else if (componentRoot.a.activePanel === "history") componentRoot.app.closeStockHistory()
            else if (componentRoot.a.bulkMode) componentRoot.app.toggleBulkMode()
            else componentRoot.app.go("admin_home")
        }
    }
    Item {
        anchors.fill: parent
        visible: !componentRoot.exporting && !componentRoot.delivering && componentRoot.a.activePanel !== "picker"  // nothing shows round a list being chosen from
        Row {
            x: 8
            y: 64
            spacing: 6
            Btn {
                width: 96
                height: 54
                size: 14
                selected: componentRoot.a.search !== ""
                text: componentRoot.a.search ? "Search: " + componentRoot.a.search : "Search"
                onTapped: componentRoot.app.openAdminSearch()
            }
            Btn {
                width: 104
                height: 54
                size: 14
                selected: componentRoot.a.categoryFilter !== ""
                text: componentRoot.a.categoryFilter || "All categories"
                onTapped: componentRoot.app.openPicker("filter_category")
            }
            Btn {
                width: 94
                height: 54
                size: 14
                selected: componentRoot.a.groupFilter !== ""
                text: componentRoot.a.groupFilter || "All groups"
                onTapped: componentRoot.app.openPicker("filter_group")
            }
            Btn {
                objectName: "lowStockFilterBtn"
                width: 118
                height: 54
                size: 14
                warning: true
                selected: !!componentRoot.a.lowStockFilter
                text: "Low stock (" + (componentRoot.a.lowStockCount || 0) + ")"
                onTapped: componentRoot.app.toggleAdminLowStock()
            }
            Btn {
                width: 64
                height: 54
                size: 14
                enabled: !!componentRoot.a.filtered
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
                model: componentRoot.a.list
                Btn {
                    required property var modelData
                    width: 500
                    height: 54
                    size: 17
                    checkable: !!componentRoot.a.bulkMode
                    selected: componentRoot.a.bulkMode ? !!modelData.bulkOn : modelData.on
                    text: modelData.name
                    rightText: modelData.price
                    note: modelData.note
                    badgeText: modelData.badge || ""
                    badgeColor: modelData.outOfStock ? "#ffdad6" : "#ffdbcf"
                    badgeTextColor: modelData.outOfStock ? "#93000a" : "#7b2e10"
                    onTapped: componentRoot.a.bulkMode ? componentRoot.app.toggleBulkProduct(modelData.key) : componentRoot.app.pick(modelData.key)
                }
            }
        }
        Column {
            x: 8
            y: 216
            width: 500
            spacing: 16
            visible: (componentRoot.a.list || []).length === 0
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
            y: 560
            width: 500
            height: 56
            visible: !detail.busy && componentRoot.v.message !== ""
            wrapMode: Text.WordWrap
            fontSizeMode: Text.Fit
            minimumPixelSize: Theme.fontSm
            maximumLineCount: 3
            elide: Text.ElideRight
            verticalAlignment: Text.AlignVCenter
            color: Theme.danger
            font.bold: true
            text: componentRoot.v.message
        }
        // What acts on the whole list stands under it.
        Row {
            objectName: "adminCatalogueActions"
            x: 8
            y: 624
            spacing: 4
            visible: !detail.busy && !componentRoot.a.bulkMode
            Btn { width: 74; height: 64; primary: true; size: 14; text: "New product"; onTapped: componentRoot.app.newProduct() }
            Btn { objectName: "receiveDeliveryBtn"; width: 76; height: 64; size: 14; text: "Receive delivery"; onTapped: componentRoot.app.openDelivery() }
            Btn { objectName: "bulkSelectBtn"; width: 60; height: 64; size: 14; text: "Select"; onTapped: componentRoot.app.toggleBulkMode() }
            Btn { width: 66; height: 64; size: 14; text: "Import CSV"; onTapped: componentRoot.app.go("import") }
            Btn { width: 74; height: 64; size: 14; text: "Export template"; onTapped: componentRoot.app.exportTemplate() }
            Btn { width: 66; height: 64; size: 14; text: "Export CSV"; onTapped: componentRoot.app.exportCatalog() }
            Btn { width: 60; height: 64; size: 14; text: "Groups"; onTapped: componentRoot.app.openPicker("groups") }
        }
        Row {
            objectName: "adminBulkActions"
            x: 8
            y: 624
            spacing: 6
            visible: !detail.busy && !!componentRoot.a.bulkMode
            Btn { objectName: "bulkSelectVisibleBtn"; width: 176; height: 64; size: 16; text: "Select visible"; onTapped: componentRoot.app.selectVisibleBulk() }
            Btn { objectName: "bulkClearSelectionBtn"; width: 156; height: 64; size: 16; enabled: (componentRoot.a.bulkCount || 0) > 0; text: "Clear"; onTapped: componentRoot.app.clearBulkSelection() }
            Btn { objectName: "bulkDoneBtn"; width: 156; height: 64; size: 16; selected: true; text: "Done"; onTapped: componentRoot.app.toggleBulkMode() }
        }
        Pager {
            objectName: "adminPager"
            x: 8
            y: 696
            buttonWidth: 160
            labelWidth: 164
            barHeight: 64
            page: componentRoot.a.page || 0
            pages: componentRoot.a.pages || 1
            onTurned: function(delta) { componentRoot.app.turnAdmin(delta) }
        }
        Item {
            x: 532
            y: 64
            width: 480
            height: 696
            property bool busy: !!componentRoot.a.activePanel && componentRoot.a.activePanel !== "detail"
            id: detail
            Label {
                visible: componentRoot.a.activePanel !== "history" && !componentRoot.a.bulkMode
                width: 344
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
                font.pixelSize: Theme.fontHeading
                font.bold: true
                text: componentRoot.a.newName ? ("New: " + componentRoot.a.newName + (componentRoot.a.newBarcode ? " (" + componentRoot.a.newBarcode + ")" : "")) : componentRoot.a.attaching && !componentRoot.a.attachPicked ? "Pick a product on the left" : (componentRoot.a.name || "")
            }
            Btn { x: 360; width: 120; height: 52; visible: !detail.busy && !componentRoot.a.bulkMode && !!componentRoot.a.key; text: "Rename"; onTapped: componentRoot.app.renameProduct() }

            // The picture stands with the product it belongs to.
            Image {
                y: 64; width: 56; height: 56
                source: componentRoot.a.picture || ""
                fillMode: Image.PreserveAspectFit
                visible: !detail.busy && !componentRoot.a.bulkMode && !!componentRoot.a.key
            }
            Btn {
                x: 64; y: 68; width: 232; height: 48
                visible: !detail.busy && !componentRoot.a.bulkMode && !!componentRoot.a.key
                text: componentRoot.a.picture ? "Change picture" : "Add picture"
                onTapped: { componentRoot.removingPicture = false; componentRoot.app.openPictures() }
            }

            Column {
                y: 128
                spacing: 8
                visible: !detail.busy && !componentRoot.a.bulkMode && !!componentRoot.a.key
                Rectangle {
                    objectName: "priceCard"
                    width: 480
                    height: priceRows.implicitHeight + 16
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Column {
                        id: priceRows
                        x: 10
                        y: 8
                        width: 460
                        spacing: 6
                        Label { height: 18; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textMuted; text: "Price and selling" }
                        Row {
                            spacing: 8
                            Btn { width: 148; height: 48; size: 20; text: componentRoot.a.price || ""; onTapped: componentRoot.app.editPrice() }
                            Btn { width: 148; height: 48; size: 16; text: "Cost: " + (componentRoot.a.cost || "none"); onTapped: componentRoot.app.editCost() }
                            Btn { width: 148; height: 48; enabled: !!componentRoot.a.taxOn; reason: "Turn on in Settings"; text: componentRoot.a.taxOn ? componentRoot.a.taxChoice : "Tax is off"; onTapped: componentRoot.app.cycleTax() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: componentRoot.a.weighed ? 226 : 148; height: 48; size: 16; text: "Category: " + (componentRoot.a.category || ""); onTapped: componentRoot.app.openPicker("category") }
                            Btn { width: componentRoot.a.weighed ? 226 : 148; height: 48; size: componentRoot.a.weighed ? 18 : 16; selected: !!componentRoot.a.weighed; text: componentRoot.a.weighed ? "Sold by weight: yes" : "Sold by weight: no"; onTapped: componentRoot.app.toggleWeighed() }
                            Btn { objectName: "sellingBtn"; visible: !componentRoot.a.weighed; width: 148; height: 48; size: 16; selected: !!(componentRoot.a.hasPack || componentRoot.a.decimals); text: componentRoot.a.sellingText || ""; onTapped: componentRoot.app.editSelling() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: 226; height: 48; enabled: (componentRoot.a.marks || []).length > 0; selected: (componentRoot.a.marks || []).some(function(mark) { return mark.on }); text: componentRoot.a.marksText || ""; onTapped: componentRoot.app.openMarks() }
                            Btn { width: 226; height: 48; selected: !!componentRoot.a.hidden; text: componentRoot.a.hidden ? "Hidden from sale screen" : "On the sale screen"; onTapped: componentRoot.app.toggleHidden() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: 226; height: 48; selected: !!componentRoot.a.favourite; text: componentRoot.a.favourite ? "Pinned to Favourites" : "Pin to Favourites"; onTapped: componentRoot.app.toggleFavourite() }
                            Btn { width: 109; height: 48; enabled: !!componentRoot.a.canMoveFavouriteUp; text: "Earlier"; onTapped: componentRoot.app.moveFavourite(-1) }
                            Btn { width: 109; height: 48; enabled: !!componentRoot.a.canMoveFavouriteDown; text: "Later"; onTapped: componentRoot.app.moveFavourite(1) }
                        }
                    }
                }
                Rectangle {
                    objectName: "stockCard"
                    width: 480
                    height: stockRows.implicitHeight + 16
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Column {
                        id: stockRows
                        x: 10
                        y: 8
                        width: 460
                        spacing: 6
                        Label { height: 18; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textMuted; text: "Catalogue and stock" }
                        Row {
                            spacing: 8
                            Btn { width: 226; height: 48; selected: !!componentRoot.a.counted; text: componentRoot.a.counted ? "Count stock: on" : "Count stock: off"; onTapped: componentRoot.app.toggleCounted() }
                            Btn { width: 226; height: 48; size: 16; text: "Barcode: " + (componentRoot.a.barcode || "none"); onTapped: componentRoot.app.editBarcode() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: componentRoot.a.weighed ? 148 : 226; height: 48; size: 16; text: "Group: " + (componentRoot.a.groupName || "none"); onTapped: componentRoot.app.openPicker("group") }
                            Btn { width: componentRoot.a.weighed ? 148 : 226; height: 48; size: 16; text: "Option: " + (componentRoot.a.sizeLabel || "none"); onTapped: componentRoot.app.editSize() }
                            Btn { width: 148; height: 48; size: 16; visible: !!componentRoot.a.weighed; text: "Default tare: " + (componentRoot.a.tareText || "none"); onTapped: componentRoot.app.editTare() }
                        }
                        Row {
                            spacing: 8
                            Btn { width: componentRoot.a.counted ? 340 : 460; height: 48; size: 16; text: "Supplier: " + (componentRoot.a.supplier || "none"); onTapped: componentRoot.app.openPicker("supplier") }
                            Btn { objectName: "stockHistoryBtn"; width: 112; height: 48; size: 15; visible: !!componentRoot.a.counted; text: "In stock: " + componentRoot.a.stock; onTapped: componentRoot.app.openStockHistory() }
                        }
                        // "Keep picture" stands where "Remove picture" was, so a double tap keeps it.
                        Item {
                            id: lastRow
                            readonly property bool asking: componentRoot.removingPicture && !!componentRoot.a.picture
                            width: 460
                            height: 48
                            visible: !!componentRoot.a.counted || !!componentRoot.a.picture
                            Btn { width: 150; height: 48; size: Theme.fontMd; visible: !!componentRoot.a.counted && !lastRow.asking; text: "Receive stock"; onTapped: componentRoot.app.startReceive() }
                            Btn { x: 158; width: 150; height: 48; size: Theme.fontMd; visible: !!componentRoot.a.counted && !lastRow.asking; text: "Correct count"; onTapped: componentRoot.app.startCorrection() }
                            Btn { x: 316; width: 144; height: 48; size: Theme.fontMd; visible: !!componentRoot.a.picture && !lastRow.asking; text: "Remove picture"; onTapped: componentRoot.removingPicture = true }
                            Btn {
                                width: 232; height: 48; size: Theme.fontMd; danger: true; selected: true
                                visible: lastRow.asking
                                text: "Remove the picture"
                                onTapped: { componentRoot.removingPicture = false; componentRoot.app.removePicture() }
                            }
                            Btn { x: 316; width: 144; height: 48; size: Theme.fontMd; visible: lastRow.asking; text: "Keep picture"; onTapped: componentRoot.removingPicture = false }
                        }
                    }
                }
            }
            Label { y: 644; width: 480; height: 48; visible: !detail.busy && !componentRoot.a.bulkMode && componentRoot.v.adminNotice !== ""; verticalAlignment: Text.AlignVCenter; wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight; color: Theme.primary; font.bold: true; text: componentRoot.v.adminNotice }

            Item {
                objectName: "bulkEditPanel"
                x: 0
                y: 0
                width: 480
                height: 696
                visible: !detail.busy && !!componentRoot.a.bulkMode

                Rectangle {
                    objectName: "bulkHeaderCard"
                    x: 0; y: 0; width: 480; height: 76
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Label {
                        x: 12; y: 10; width: 320; height: 30
                        verticalAlignment: Text.AlignVCenter
                        font.pixelSize: Theme.fontHeading
                        font.bold: true
                        text: "Bulk edit"
                    }
                    Label {
                        objectName: "bulkSelectedCount"
                        x: 12; y: 42; width: 320; height: 22
                        verticalAlignment: Text.AlignVCenter
                        font.pixelSize: Theme.fontSm
                        color: Theme.textMuted
                        text: componentRoot.a.bulkCountText || "0 products selected"
                    }
                    Btn {
                        objectName: "bulkResetFieldsBtn"
                        x: 344; y: 14; width: 124; height: 48
                        size: 15
                        enabled: !!componentRoot.a.bulkHasChanges
                        text: "Reset fields"
                        onTapped: componentRoot.app.resetBulkFields()
                    }
                }

                Rectangle {
                    objectName: "bulkCatalogueCard"
                    visible: !componentRoot.a.bulkConfirming
                    x: 0; y: 84; width: 480; height: 178
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Label {
                        x: 10; y: 8; width: 460; height: 20
                        verticalAlignment: Text.AlignVCenter
                        font.pixelSize: Theme.fontMd
                        font.bold: true
                        text: "Catalogue fields"
                    }
                    Row {
                        x: 10; y: 34; spacing: 8
                        Btn {
                            objectName: "bulkCategoryBtn"
                            width: 148; height: 52; size: 15
                            selected: !!componentRoot.a.bulkCategoryStaged
                            text: "Category: " + (componentRoot.a.bulkCategoryLabel || "No change")
                            onTapped: componentRoot.app.openPicker("bulk_category")
                        }
                        Btn {
                            objectName: "bulkTaxBtn"
                            width: 148; height: 52; size: 15
                            enabled: !!componentRoot.a.taxOn
                            reason: "Turn on in Settings"
                            selected: !!componentRoot.a.bulkTaxStaged
                            text: componentRoot.a.taxOn ? ("Tax: " + (componentRoot.a.bulkTaxLabel || "No change")) : "Tax is off"
                            onTapped: componentRoot.app.cycleBulkTax()
                        }
                        Btn {
                            objectName: "bulkSupplierBtn"
                            width: 148; height: 52; size: 15
                            selected: !!componentRoot.a.bulkSupplierStaged
                            text: "Supplier: " + (componentRoot.a.bulkSupplierLabel || "No change")
                            onTapped: componentRoot.app.openPicker("bulk_supplier")
                        }
                    }
                    Label {
                        x: 10; y: 94; width: 460; height: 18
                        verticalAlignment: Text.AlignVCenter
                        font.pixelSize: Theme.fontSm
                        color: Theme.textMuted
                        text: "Visibility"
                    }
                    Row {
                        x: 10; y: 118; spacing: 8
                        Btn {
                            objectName: "bulkVisUnchangedBtn"
                            width: 148; height: 48; size: 15
                            selected: componentRoot.a.bulkVisibility === "unchanged"
                            text: "No change"
                            onTapped: componentRoot.app.setBulkVisibility("unchanged")
                        }
                        Btn {
                            objectName: "bulkVisShowBtn"
                            width: 148; height: 48; size: 15
                            selected: componentRoot.a.bulkVisibility === "show"
                            text: "Show on sale"
                            onTapped: componentRoot.app.setBulkVisibility("show")
                        }
                        Btn {
                            objectName: "bulkVisHideBtn"
                            width: 148; height: 48; size: 15
                            selected: componentRoot.a.bulkVisibility === "hide"
                            text: "Hide from sale"
                            onTapped: componentRoot.app.setBulkVisibility("hide")
                        }
                    }
                }

                Rectangle {
                    objectName: "bulkPriceCard"
                    visible: !componentRoot.a.bulkConfirming
                    x: 0; y: 270; width: 480; height: 196
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Label {
                        x: 10; y: 8; width: 460; height: 20
                        verticalAlignment: Text.AlignVCenter
                        font.pixelSize: Theme.fontMd
                        font.bold: true
                        text: "Price adjustment"
                    }
                    Row {
                        x: 10; y: 34; spacing: 8
                        Btn {
                            objectName: "bulkPriceNoneBtn"
                            width: 148; height: 48; size: 15
                            selected: componentRoot.a.bulkPriceMode === "none"
                            text: "No change"
                            onTapped: componentRoot.app.editBulkPrice("none", 0)
                        }
                        Btn {
                            objectName: "bulkPricePercentBtn"
                            width: 148; height: 48; size: 15
                            selected: componentRoot.a.bulkPriceMode === "percent"
                            text: "Percent %"
                            onTapped: componentRoot.app.editBulkPrice("percent", 0)
                        }
                        Btn {
                            objectName: "bulkPriceFixedBtn"
                            width: 148; height: 48; size: 15
                            selected: componentRoot.a.bulkPriceMode === "fixed"
                            text: "Fixed $"
                            onTapped: componentRoot.app.editBulkPrice("fixed", 0)
                        }
                    }
                    Rectangle {
                        x: 10; y: 90; width: 460; height: 64
                        radius: Theme.radiusMd
                        color: Theme.surfaceMuted
                        border.color: Theme.borderSubtle
                        Label {
                            anchors.fill: parent
                            visible: componentRoot.a.bulkPriceMode === "none"
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                            font.pixelSize: Theme.fontSm
                            color: Theme.textMuted
                            text: "Choose Percent % or Fixed $ to adjust prices"
                        }
                        Row {
                            x: 8; y: 8; spacing: 6
                            visible: componentRoot.a.bulkPriceMode !== "none"
                            Btn {
                                objectName: "bulkPriceStepBigDown"
                                width: 68; height: 48; size: 15
                                text: componentRoot.a.bulkPriceMode === "percent" ? "-5%" : "-$1.00"
                                onTapped: componentRoot.app.editBulkPrice(componentRoot.a.bulkPriceMode, componentRoot.a.bulkPriceMode === "percent" ? -5 : -100)
                            }
                            Btn {
                                objectName: "bulkPriceStepSmallDown"
                                width: 68; height: 48; size: 15
                                text: componentRoot.a.bulkPriceMode === "percent" ? "-1%" : "-$0.25"
                                onTapped: componentRoot.app.editBulkPrice(componentRoot.a.bulkPriceMode, componentRoot.a.bulkPriceMode === "percent" ? -1 : -25)
                            }
                        }
                        Label {
                            objectName: "bulkPriceValue"
                            x: 152; y: 0; width: 156; height: 64
                            visible: componentRoot.a.bulkPriceMode !== "none"
                            horizontalAlignment: Text.AlignHCenter
                            verticalAlignment: Text.AlignVCenter
                            font.pixelSize: Theme.fontHeading
                            font.bold: true
                            text: componentRoot.a.bulkPriceText || ""
                        }
                        Row {
                            x: 310; y: 8; spacing: 6
                            visible: componentRoot.a.bulkPriceMode !== "none"
                            Btn {
                                objectName: "bulkPriceStepSmallUp"
                                width: 68; height: 48; size: 15
                                text: componentRoot.a.bulkPriceMode === "percent" ? "+1%" : "+$0.25"
                                onTapped: componentRoot.app.editBulkPrice(componentRoot.a.bulkPriceMode, componentRoot.a.bulkPriceMode === "percent" ? 1 : 25)
                            }
                            Btn {
                                objectName: "bulkPriceStepBigUp"
                                width: 68; height: 48; size: 15
                                text: componentRoot.a.bulkPriceMode === "percent" ? "+5%" : "+$1.00"
                                onTapped: componentRoot.app.editBulkPrice(componentRoot.a.bulkPriceMode, componentRoot.a.bulkPriceMode === "percent" ? 5 : 100)
                            }
                        }
                    }
                    Label {
                        x: 10; y: 162; width: 460; height: 24
                        verticalAlignment: Text.AlignVCenter
                        font.pixelSize: Theme.fontSm
                        color: Theme.textMuted
                        text: "Prices round to nearest cent and stay above $0.00"
                    }
                }

                Rectangle {
                    objectName: "bulkSummaryCard"
                    visible: !componentRoot.a.bulkConfirming
                    x: 0; y: 474; width: 480; height: 76
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    Label {
                        objectName: "bulkSummaryText"
                        x: 12; y: 8; width: 456; height: 60
                        verticalAlignment: Text.AlignVCenter
                        wrapMode: Text.WordWrap
                        maximumLineCount: 3
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontSm
                        text: componentRoot.a.bulkSummary || ""
                    }
                }

                Btn {
                    objectName: "bulkReviewBtn"
                    x: 0; y: 632; width: 480; height: 64
                    primary: true
                    visible: !componentRoot.a.bulkConfirming
                    enabled: !!componentRoot.a.canReviewBulk
                    reason: componentRoot.a.bulkDisabledReason || ""
                    text: componentRoot.a.bulkReviewText || "Review & apply"
                    onTapped: componentRoot.app.reviewBulkEdit()
                }

                Item {
                    objectName: "bulkConfirmPanel"
                    x: 0; y: 84; width: 480; height: 612
                    Flickable {
                        id: confirmationScroll
                        x: 12; y: 96; width: 456; height: 348
                        clip: true
                        contentHeight: detailsText.implicitHeight
                        boundsBehavior: Flickable.StopAtBounds
                        onVisibleChanged: contentY = 0
                        Label {
                            id: detailsText
                            width: 456
                            wrapMode: Text.Wrap
                            font.pixelSize: Theme.fontHeading
                            text: componentRoot.a.bulkDetails || ""
                        }
                    }
                    visible: !!componentRoot.a.bulkConfirming
                    Rectangle {
                        x: 0; y: 0; width: 480; height: 88
                        radius: Theme.radiusMd
                        color: Theme.warningSurface
                        border.color: Theme.warningBorder
                        Label {
                            x: 12; y: 6; width: 456; height: 76
                            verticalAlignment: Text.AlignVCenter
                            wrapMode: Text.WordWrap
                            maximumLineCount: 2
                            elide: Text.ElideRight
                            font.pixelSize: Theme.fontSm
                            font.bold: true
                            color: Theme.warningText
                            text: "Apply these changes to " + (componentRoot.a.bulkCount || 0) + ((componentRoot.a.bulkCount || 0) === 1 ? " product" : " products") + " now? Existing basket lines keep their prices."
                        }
                    }
                    Row {
                        x: 0; y: 460; spacing: 8
                        Btn {
                            objectName: "bulkCancelConfirmBtn"
                            width: 156; height: 64
                            text: "Cancel"
                            onTapped: componentRoot.app.cancelBulkEdit()
                        }
                        Btn {
                            objectName: "bulkApplyBtn"
                            width: 316; height: 64
                            primary: true
                            text: componentRoot.a.bulkApplyText || "Apply"
                            onTapped: componentRoot.app.applyBulkEdit()
                        }
                    }
                }
            }

            Column {
                y: 72
                width: 480
                spacing: 16
                visible: componentRoot.a.activePanel === "attaching"
                Label { width: 480; font.pixelSize: Theme.fontTitle; text: "Scanned code " + componentRoot.a.attaching }
                Label {
                    width: 480
                    wrapMode: Text.WordWrap
                    color: Theme.textMuted
                    text: !componentRoot.a.attachPicked ? "Its barcode will be this code from then on."
                        : componentRoot.a.barcode ? "Its barcode is " + componentRoot.a.barcode + " now. This one will replace it, and the old one stops working."
                        : "It has no barcode yet."
                }
                Row {
                    spacing: 8
                    Btn { width: 144; height: 72; text: "Cancel"; onTapped: componentRoot.app.cancelAttach() }
                    Btn { width: 328; height: 72; primary: true; text: componentRoot.a.attachPicked ? "Save as its barcode" : "Pick a product first"; enabled: !!componentRoot.a.attachPicked; onTapped: componentRoot.app.saveAttached() }
                }
                Message { app: componentRoot.app; width: 480 }
            }

            Column {
                y: 64
                spacing: 8
                visible: componentRoot.a.activePanel === "marking"
                Label { width: 480; wrapMode: Text.WordWrap; text: "Which of these may pay for it? Tap another product to go on to it." }
                Repeater {
                    model: componentRoot.a.activePanel === "marking" ? componentRoot.a.marks : []
                    Btn { required property var modelData; width: 480; height: 48; selected: modelData.on; text: modelData.name + (modelData.on ? ": yes" : ": no"); onTapped: componentRoot.app.markProduct(modelData.key) }
                }
                Btn { width: 480; height: 64; primary: true; text: "Done"; onTapped: componentRoot.app.closeMarks() }
                Label { width: 480; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: componentRoot.v.message }
            }

            Item {
                y: 64
                width: 480
                height: 560
                visible: componentRoot.a.activePanel === "pricing" || componentRoot.a.activePanel === "cost" || componentRoot.a.activePanel === "receiving" || componentRoot.a.activePanel === "tare" || componentRoot.a.activePanel === "threshold"
                Label {
                    font.pixelSize: Theme.fontH2
                    text: componentRoot.a.activePanel === "threshold"
                        ? "Low alert" + (componentRoot.a.unit ? " (" + componentRoot.a.unit + ")" : "") + ": " + (componentRoot.v.entry || "off")
                        : componentRoot.a.activePanel === "tare"
                            ? "Default tare (" + (componentRoot.a.unit || "") + "): " + (componentRoot.v.entry || "0")
                            : componentRoot.a.activePanel === "receiving"
                                ? "Receive " + (componentRoot.v.entry || "0") + (componentRoot.a.unit ? " " + componentRoot.a.unit : "")
                                : componentRoot.a.activePanel === "cost"
                                    ? "Unit cost $" + (componentRoot.v.entry || "0")
                                    : "Price $" + (componentRoot.v.entry || "0")
                }
                Keypad { app: componentRoot.app; y: 52; keyHeight: 64 }
                Btn {
                    visible: componentRoot.a.activePanel !== "threshold"
                    x: 0; y: 348; width: componentRoot.a.activePanel === "cost" ? 116 : 128; height: 64; text: "Cancel"; onTapped: componentRoot.app.pick(componentRoot.a.key)
                }
                Btn {
                    x: 124; y: 348; width: 128; height: 64
                    visible: componentRoot.a.activePanel === "cost"
                    enabled: componentRoot.a.cost !== ""
                    text: "Clear cost"
                    onTapped: componentRoot.app.clearCost()
                }
                Btn {
                    visible: componentRoot.a.activePanel !== "threshold"
                    x: componentRoot.a.activePanel === "cost" ? 260 : 136; y: 348; width: componentRoot.a.activePanel === "cost" ? 204 : 328; height: 64; primary: true
                    text: componentRoot.a.activePanel === "tare" ? "Save tare" : componentRoot.a.activePanel === "receiving" ? "Receive stock" : componentRoot.a.activePanel === "cost" ? "Save cost" : "Save price"
                    enabled: componentRoot.a.activePanel === "tare" ? componentRoot.v.entry !== "" : componentRoot.a.activePanel === "receiving" ? componentRoot.v.entry !== "" : componentRoot.a.activePanel === "cost" ? !!componentRoot.a.canSaveCost : !!componentRoot.a.canSavePrice
                    reason: componentRoot.a.activePanel === "tare" ? "Enter a tare" : componentRoot.a.activePanel === "receiving" ? "Enter a quantity" : componentRoot.a.activePanel === "cost" ? "Enter a cost" : (componentRoot.a.priceHint ? "Price must be over $0" : "Enter a price")
                    onTapped: componentRoot.a.activePanel === "tare" ? componentRoot.app.saveTare() : componentRoot.a.activePanel === "receiving" ? componentRoot.app.saveReceive() : componentRoot.a.activePanel === "cost" ? componentRoot.app.saveCost() : componentRoot.app.savePrice()
                }
                Btn {
                    visible: componentRoot.a.activePanel === "threshold"
                    x: 0; y: 348; width: 116; height: 64
                    text: "Cancel"
                    onTapped: componentRoot.app.pick(componentRoot.a.key)
                }
                Btn {
                    visible: componentRoot.a.activePanel === "threshold"
                    x: 124; y: 348; width: 120; height: 64
                    text: "Clear alert"
                    enabled: componentRoot.a.threshold !== "" || componentRoot.v.entry !== ""
                    onTapped: componentRoot.app.clearThreshold()
                }
                Btn {
                    visible: componentRoot.a.activePanel === "threshold"
                    x: 252; y: 348; width: 212; height: 64; primary: true
                    text: "Save alert"
                    enabled: componentRoot.v.entry !== ""
                    reason: "Enter a threshold"
                    onTapped: componentRoot.app.saveThreshold()
                }
                Label { y: 424; width: 464; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: componentRoot.v.message || (componentRoot.a.activePanel === "pricing" ? (componentRoot.a.priceHint || "") : componentRoot.a.activePanel === "cost" ? (componentRoot.a.costHint || "") : "") }
            }

            Item {
                objectName: "sellingPanel"
                y: 64
                width: 480
                height: 572
                visible: componentRoot.a.activePanel === "selling"
                Label { width: 480; font.bold: true; text: "Quantities sold by the piece" }
                Row {
                    y: 28
                    spacing: 8
                    Btn { width: 236; height: 56; selected: !componentRoot.a.decimals; text: "Whole numbers"; onTapped: componentRoot.app.setDecimals(false) }
                    Btn { width: 236; height: 56; selected: !!componentRoot.a.decimals; enabled: !componentRoot.a.hasPack; reason: "Remove the pack first"; text: "Up to 2 decimals"; onTapped: componentRoot.app.setDecimals(true) }
                }
                Label { y: 96; width: 480; font.bold: true; text: "A pack at its own price" }
                Row {
                    y: 124
                    spacing: 8
                    enabled: !componentRoot.a.decimals
                    Btn { width: 156; height: 56; size: 16; text: "Name: " + (componentRoot.a.packName || "none"); onTapped: componentRoot.app.editPackName() }
                    Btn { width: 156; height: 56; size: 16; selected: componentRoot.a.packField === "size"; text: "Pieces: " + (componentRoot.a.packSize || "none"); onTapped: componentRoot.app.pickPackField("size") }
                    Btn { width: 152; height: 56; size: 16; selected: componentRoot.a.packField === "price"; text: "Price: $" + (componentRoot.a.packPrice || "0"); onTapped: componentRoot.app.pickPackField("price") }
                }
                Keypad { app: componentRoot.app; y: 188; keyHeight: 54; allowDecimal: componentRoot.a.packField === "price" }
                Column {
                    x: 344
                    y: 188
                    spacing: 8
                    Btn { width: 136; height: 64; primary: true; text: "Save pack"; enabled: !componentRoot.a.decimals; reason: "Whole numbers only"; onTapped: componentRoot.app.savePack() }
                    Btn { width: 136; height: 64; text: "Remove pack"; enabled: !!componentRoot.a.hasPack; onTapped: componentRoot.app.removePack() }
                    Btn { width: 136; height: 64; text: "Done"; onTapped: componentRoot.app.pick(componentRoot.a.key) }
                }
                Label { y: 444; width: 480; wrapMode: Text.WordWrap; color: Theme.textMuted; font.pixelSize: Theme.fontSm; text: "A line with at least this many pieces is charged the pack's price per piece." }
                Label { y: 492; width: 480; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: componentRoot.v.message }
            }

            Item {
                objectName: "stockHistoryPanel"
                y: 0
                width: 480
                height: 620
                visible: componentRoot.a.activePanel === "history"
                Label {
                    x: 0; y: 0; width: 360
                    font.pixelSize: 22; font.bold: true
                    maximumLineCount: 1; elide: Text.ElideRight
                    text: componentRoot.a.name || ""
                }
                Label {
                    x: 0; y: 28; width: 360
                    font.pixelSize: 14; color: "#43474e"
                    maximumLineCount: 1; elide: Text.ElideRight
                    text: "In stock: " + componentRoot.a.stock + (componentRoot.a.unit ? " " + componentRoot.a.unit : "") + "  \u00b7  Low alert: " + (componentRoot.a.threshold || "off")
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
                            model: componentRoot.a.history ? componentRoot.a.history.rows : []
                            Item {
                                id: delegateItem
                                required property var modelData
                                width: 478; height: 63
                                Label { x: 10; y: 0; width: 106; height: 62; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; color: "#171c1f"; elide: Text.ElideRight; text: delegateItem.modelData.at }
                                Label { x: 120; y: 0; width: 76; height: 62; verticalAlignment: Text.AlignVCenter; font.pixelSize: 13; color: "#171c1f"; elide: Text.ElideRight; text: delegateItem.modelData.kind }
                                Label {
                                    x: 200; y: 0; width: 58; height: 62
                                    verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight
                                    font.pixelSize: 14; font.bold: true
                                    color: delegateItem.modelData.positive ? "#09522f" : delegateItem.modelData.negative ? "#ba1a1a" : "#171c1f"
                                    text: delegateItem.modelData.delta
                                }
                                Label { x: 264; y: 0; width: 58; height: 62; verticalAlignment: Text.AlignVCenter; horizontalAlignment: Text.AlignRight; font.pixelSize: 13; color: "#171c1f"; text: delegateItem.modelData.balance }
                                Label {
                                    x: 332; y: 4; width: 138; height: 54
                                    verticalAlignment: Text.AlignVCenter
                                    wrapMode: Text.WordWrap; maximumLineCount: 2; elide: Text.ElideRight
                                    font.pixelSize: 13; color: "#43474e"
                                    text: delegateItem.modelData.note
                                }
                                Rectangle { x: 0; y: 62; width: 478; height: 1; color: "#dfe3e7" }
                            }
                        }
                    }
                    Label {
                        anchors.centerIn: parent
                        visible: !componentRoot.a.history || componentRoot.a.history.rows.length === 0
                        font.pixelSize: 18; color: "#5b6670"
                        text: "No stock movements yet"
                    }
                }

                Btn {
                    x: 0; y: 560; width: 100; height: 64; size: 16
                    text: "Older"
                    enabled: !!componentRoot.a.history && componentRoot.a.history.page + 1 < componentRoot.a.history.pages
                    onTapped: componentRoot.app.turnStockHistory(1)
                }
                Btn {
                    x: 108; y: 560; width: 100; height: 64; size: 16
                    text: "Newer"
                    enabled: !!componentRoot.a.history && componentRoot.a.history.page > 0
                    onTapped: componentRoot.app.turnStockHistory(-1)
                }
                Label {
                    x: 212; y: 560; width: 94; height: 64
                    horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
                    font.pixelSize: 13; color: "#43474e"
                    text: componentRoot.a.history ? ("Page " + (componentRoot.a.history.page + 1) + " of " + componentRoot.a.history.pages) : "Page 1 of 1"
                }
                Btn {
                    x: 312; y: 560; width: 168; height: 64; primary: true; size: 16
                    text: "Receive stock"
                    onTapped: componentRoot.app.startReceive()
                }
            }

            Item {
                y: 64
                width: 480
                height: 560
                visible: componentRoot.a.activePanel === "correcting"
                Label { font.pixelSize: Theme.fontH2; font.bold: true; text: "New count: " + (componentRoot.v.entry || "0") + (componentRoot.a.unit ? " " + componentRoot.a.unit : "") }
                Row {
                    y: 40
                    spacing: 6
                    Grid {
                        columns: 2
                        spacing: 6
                        Repeater {
                            model: componentRoot.a.correctionReasons
                            Btn {
                                required property var modelData
                                width: 152; height: 48; size: 16
                                selected: componentRoot.a.correctionReason === modelData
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
                    color: componentRoot.a.correctionReason ? Theme.textPrimary : Theme.danger
                    text: componentRoot.a.correctionReason ? "Reason: " + componentRoot.a.correctionReason : "Choose or type a reason (required)"
                }
                Keypad { app: componentRoot.app; y: 180; keyHeight: 54 }
                Btn { x: 0; y: 428; width: 128; height: 64; text: "Cancel"; onTapped: componentRoot.app.pick(componentRoot.a.key) }
                Btn {
                    x: 136; y: 428; width: 328; height: 64; primary: true
                    text: "Save count"
                    enabled: componentRoot.v.entry !== "" && !!componentRoot.a.correctionReason
                    reason: !componentRoot.a.correctionReason ? "Choose a reason" : "Enter a count"
                    onTapped: componentRoot.app.saveCorrection()
                }
                Label { y: 500; width: 464; wrapMode: Text.WordWrap; color: Theme.danger; font.bold: true; text: componentRoot.v.message }
            }
        }
        PicturePicker { app: componentRoot.app;
            y: 56
            width: 1024
            height: 712
            z: 2
            visible: componentRoot.a.activePanel === "pictures"
            pictures: componentRoot.pic
            productName: componentRoot.a.name || ""
            message: componentRoot.v.message
        }
    }
    DeliveryReceiveView {
        app: componentRoot.app
        anchors.fill: parent
        visible: componentRoot.delivering && componentRoot.a.activePanel !== "picker"
    }
    ChoicePicker { app: componentRoot.app; p: componentRoot.pkr; visible: !componentRoot.exporting && componentRoot.a.activePanel === "picker" && !componentRoot.grp.open }
    GroupEditor { app: componentRoot.app; g: componentRoot.grp; visible: !componentRoot.exporting && componentRoot.a.activePanel === "picker" && !!g.open }

    // ----- where to save exported CSV -----
    Item {
        y: 120
        visible: componentRoot.exporting
        Label {
            x: 16; y: -48; width: 992; font.pixelSize: Theme.fontTitle; font.bold: true
            text: componentRoot.a.exportKind === "template" ? "Where should the template be saved?" : "Where should the catalogue be saved?"
        }
        FolderList {
            x: 8
            f: componentRoot.a.exportFiles || ({})
            empty: componentRoot.a.exportKind === "template"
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
            Label { width: 392; wrapMode: Text.WrapAnywhere; text: componentRoot.a.exportFileName || "" }
            Label {
                width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted
                text: componentRoot.a.exportKind === "template"
                    ? "A starter CSV file with example columns and rows."
                    : "If there is one of that name already, this one gets a number and nothing is replaced."
            }
            Label { width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "The file is not encrypted: anyone who has it can read it." }
            Label { width: 392; wrapMode: Text.WordWrap; font.bold: true; color: Theme.danger; text: componentRoot.a.exportFiles ? componentRoot.a.exportFiles.error : "" }
        }
        Btn { x: 624; y: 392; width: 392; height: 64; text: "Cancel"; enabled: !componentRoot.exportBusy; onTapped: componentRoot.app.adminExportCancel() }
        Btn { x: 624; y: 480; width: 392; height: 64; primary: true; text: "Save here"; enabled: !componentRoot.exportBusy; onTapped: componentRoot.app.adminExportSaveHere() }
    }

    // Busy overlay while off-UI-thread work runs
    BusyOverlay {
        z: 3
        visible: componentRoot.exportBusy
        text: (componentRoot.a.exportFiles && componentRoot.a.exportFiles.busyText) || "Working..."
    }
}
