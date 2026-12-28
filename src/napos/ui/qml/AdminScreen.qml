import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var a: v.admin
    Header { app: componentRoot.app; title: "ADMIN  \u00b7  Products"; admin: true; bannerRight: 444 }
    Image {
        x: 452; y: 4; width: 48; height: 48; source: a.picture || ""
        fillMode: Image.PreserveAspectFit
        visible: !detail.busy
    }
    Btn {
        x: 508; y: 4; width: 162; height: 48; visible: !detail.busy && !!a.key
        text: a.picture ? "Change picture" : "Add picture"
        onTapped: componentRoot.app.openPictures()
    }
    Btn {
        x: 678; y: 4; width: 162; height: 48; visible: !detail.busy && !!a.picture
        text: "Remove picture"
        onTapped: componentRoot.app.removePicture()
    }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; onTapped: componentRoot.app.go("sell") }
    Row {
        x: 8
        y: 64
        spacing: 8
        Repeater {
            model: v.hasAgent ? ["Products", "Sales", "Invoices", "Payouts", "Reports", "Settings", "Agent proposals"]
                              : ["Products", "Sales", "Invoices", "Payouts", "Reports", "Settings"]
            Btn {
                width: v.hasAgent ? 137 : 161
                text: modelData === "Agent proposals" && v.agentPending ? modelData + " (" + v.agentPending + ")" : modelData
                selected: modelData === "Products"
                onTapped: {
                    if (modelData === "Reports") componentRoot.app.go("reports")
                    if (modelData === "Sales") componentRoot.app.go("refund")
                    if (modelData === "Invoices") componentRoot.app.go("invoices")
                    if (modelData === "Payouts") componentRoot.app.go("payouts")
                    if (modelData === "Settings") componentRoot.app.go("settings")
                    if (modelData === "Agent proposals") componentRoot.app.go("agent")
                }
            }
        }
    }
    Row {
        x: 8
        y: 128
        spacing: 8
        Btn {
            width: 136
            height: 54
            size: 15
            selected: a.search !== ""
            text: a.search ? "Search: " + a.search : "Search"
            onTapped: componentRoot.app.openAdminSearch()
        }
        Btn {
            width: 126
            height: 54
            size: 15
            selected: a.categoryFilter !== ""
            text: a.categoryFilter || "All categories"
            onTapped: componentRoot.app.cycleAdminCategory()
        }
        Btn {
            width: 134
            height: 54
            size: 15
            selected: a.supplierFilter !== ""
            text: a.supplierFilterText || "All suppliers"
            onTapped: componentRoot.app.cycleAdminSupplier()
        }
        Btn {
            width: 80
            height: 54
            size: 15
            enabled: a.filtered
            text: "Clear"
            onTapped: componentRoot.app.clearAdminFilters()
        }
    }
    Column {
        objectName: "adminProductList"
        x: 8
        y: 190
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
                onTapped: componentRoot.app.pick(modelData.key)
            }
        }
    }
    Column {
        x: 8
        y: 280
        width: 500
        spacing: 16
        visible: a.list.length === 0
        Label {
            width: 500
            horizontalAlignment: Text.AlignHCenter
            color: "#5b6670"
            font.pixelSize: 22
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
        y: 624
        width: 500
        height: 64
        visible: !detail.busy && v.message !== ""
        wrapMode: Text.WordWrap
        maximumLineCount: 3
        elide: Text.ElideRight
        verticalAlignment: Text.AlignVCenter
        color: "#a3261b"
        font.bold: true
        text: v.message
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
        y: 128
        width: 480
        height: 632
        property bool busy: a.pricing || a.receiving || a.correcting || !!a.editingTare || !!a.attaching || !!a.marking || !!a.pickingSupplier || !!a.bulkSupplier
        id: detail
        Label {
            width: 344
            visible: !a.bulkSupplier
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
            font.pixelSize: 24
            font.bold: true
            text: a.newName ? ("New: " + a.newName + (a.newBarcode ? " (" + a.newBarcode + ")" : "")) : a.attaching && !a.attachPicked ? "Pick a product on the left" : a.name
        }
        Btn { x: 360; width: 120; height: 52; visible: !detail.busy && !!a.key; text: "Rename"; onTapped: componentRoot.app.renameProduct() }

        Column {
            y: 58
            spacing: 7
            visible: !detail.busy && !!a.key
            Row {
                spacing: 8
                Btn { width: 232; height: 48; size: 22; text: a.price; onTapped: componentRoot.app.editPrice() }
                Btn { width: 240; height: 48; enabled: a.taxOn; reason: "Turn on in Settings"; text: a.taxOn ? a.taxChoice : "Tax is off"; onTapped: componentRoot.app.cycleTax() }
            }
            Row {
                spacing: 8
                Btn { width: 156; height: 48; size: 17; text: "Category: " + a.category; onTapped: componentRoot.app.cycleCategory() }
                Btn { width: 68; height: 48; size: 17; text: "New"; onTapped: componentRoot.app.newCategory() }
                Btn { width: 240; height: 48; selected: a.weighed; text: a.weighed ? "Sold by weight: yes" : "Sold by weight: no"; onTapped: componentRoot.app.toggleWeighed() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 48; enabled: a.marks.length > 0; selected: a.marks.some(function(mark) { return mark.on }); text: a.marksText; onTapped: componentRoot.app.openMarks() }
                Btn { width: 240; height: 48; selected: a.hidden; text: a.hidden ? "Hidden from sale screen" : "On the sale screen"; onTapped: componentRoot.app.toggleHidden() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 48; selected: a.counted; text: a.counted ? "Count stock: on" : "Count stock: off"; onTapped: componentRoot.app.toggleCounted() }
                Btn { width: 240; height: 48; size: 16; text: "Barcode: " + (a.barcode || "none"); onTapped: componentRoot.app.editBarcode() }
            }
            Row {
                spacing: 8
                Btn { width: 232; height: 48; selected: a.favourite; text: a.favourite ? "Pinned to Favourites" : "Pin to Favourites"; onTapped: componentRoot.app.toggleFavourite() }
                Btn { width: 116; height: 48; enabled: a.canMoveFavouriteUp; text: "Earlier"; onTapped: componentRoot.app.moveFavourite(-1) }
                Btn { width: 116; height: 48; enabled: a.canMoveFavouriteDown; text: "Later"; onTapped: componentRoot.app.moveFavourite(1) }
            }
            Row {
                spacing: 8
                Btn { width: a.weighed ? 156 : 232; height: 48; size: 16; text: "Group: " + (a.groupName || "none"); onTapped: componentRoot.app.editGroup() }
                Btn { width: a.weighed ? 156 : 240; height: 48; size: 16; text: "Size: " + (a.sizeLabel || "none"); onTapped: componentRoot.app.editSize() }
                Btn { width: 152; height: 48; size: 16; visible: !!a.weighed; text: "Default tare: " + (a.tareText || "none"); onTapped: componentRoot.app.editTare() }
            }
            Row {
                spacing: 8
                Btn { width: a.counted ? 232 : 480; height: 48; size: 16; text: "Supplier: " + (a.supplier || "none"); onTapped: componentRoot.app.openSupplierPicker() }
                Label { width: 240; height: 48; visible: a.counted; verticalAlignment: Text.AlignVCenter; font.pixelSize: 22; text: "In stock: " + a.stock }
            }
            Row {
                spacing: 8
                visible: a.counted
                Btn { width: 232; height: 48; text: "Receive stock"; onTapped: componentRoot.app.startReceive() }
                Btn { width: 240; height: 48; text: "Correct count"; onTapped: componentRoot.app.startCorrection() }
            }
        }
        Row {
            y: 496
            spacing: 8
            visible: !detail.busy
            Btn { width: 156; height: 56; text: "Import CSV"; onTapped: componentRoot.app.go("import") }
            Btn { width: 156; height: 56; text: "Export template"; onTapped: componentRoot.app.exportTemplate() }
            Btn { width: 152; height: 56; text: "Export CSV"; onTapped: componentRoot.app.exportCatalog() }
        }
        Btn { y: 556; width: 232; height: 64; primary: true; visible: !detail.busy; text: "New product"; onTapped: componentRoot.app.newProduct() }
        Label { x: 244; y: 556; width: 236; height: 64; visible: !detail.busy && v.adminNotice !== ""; wrapMode: Text.WordWrap; maximumLineCount: 3; color: "#14633f"; font.bold: true; text: v.adminNotice }

        Column {
            y: 72
            width: 480
            spacing: 16
            visible: !!a.attaching
            Label { width: 480; font.pixelSize: 22; text: "Scanned code " + a.attaching }
            Label {
                width: 480
                wrapMode: Text.WordWrap
                color: "#4a545e"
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
            Label { width: 480; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
        }

        Item {
            objectName: "supplierPickerPanel"
            y: 58
            width: 480
            height: 574
            visible: !!a.pickingSupplier
            Label {
                width: 480
                height: 24
                font.pixelSize: 16
                color: "#4a545e"
                text: "Tap a supplier to save it, or assign to many products."
            }
            Row {
                y: 32
                spacing: 8
                Btn {
                    width: 236
                    height: 52
                    size: 16
                    selected: !a.supplier
                    text: "No supplier"
                    onTapped: componentRoot.app.pickSupplier("")
                }
                Btn {
                    width: 236
                    height: 52
                    size: 16
                    text: "New supplier"
                    onTapped: componentRoot.app.editSupplier()
                }
            }
            Grid {
                y: 92
                columns: 2
                spacing: 8
                Repeater {
                    model: a.pickingSupplier ? (a.supplierChoices || []) : []
                    Btn {
                        width: 236
                        height: 52
                        size: 16
                        selected: !!modelData.on
                        text: modelData.name
                        onTapped: componentRoot.app.pickSupplier(modelData.name)
                    }
                }
            }
            Label {
                y: 108
                width: 480
                visible: !!a.pickingSupplier && (a.supplierChoices || []).length === 0
                color: "#5b6670"
                font.pixelSize: 16
                text: "No saved suppliers yet. Tap New supplier to add one."
            }
            Row {
                y: 332
                spacing: 8
                visible: (a.supplierPages || 1) > 1
                Btn {
                    width: 152
                    height: 48
                    size: 16
                    enabled: (a.supplierPage || 0) > 0
                    text: "Previous"
                    onTapped: componentRoot.app.turnSupplierPicker(-1)
                }
                Label {
                    width: 160
                    height: 48
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    text: "Page " + ((a.supplierPage || 0) + 1) + " of " + (a.supplierPages || 1)
                }
                Btn {
                    width: 152
                    height: 48
                    size: 16
                    enabled: (a.supplierPage || 0) + 1 < (a.supplierPages || 1)
                    text: "Next"
                    onTapped: componentRoot.app.turnSupplierPicker(1)
                }
            }
            Btn {
                y: 394
                width: 480
                height: 52
                size: 17
                text: "Assign to many products"
                onTapped: componentRoot.app.openBulkSupplier()
            }
            Btn {
                y: 454
                width: 480
                height: 52
                size: 17
                text: "Cancel"
                onTapped: componentRoot.app.closeSupplierPicker()
            }
            Label {
                y: 514
                width: 480
                height: 54
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
                color: "#a3261b"
                font.bold: true
                text: v.message
            }
        }

        Item {
            objectName: "bulkSupplierPanel"
            y: 0
            width: 480
            height: 632
            visible: !!a.bulkSupplier
            Row {
                spacing: 8
                Label {
                    width: 344
                    height: 48
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: 21
                    font.bold: true
                    elide: Text.ElideRight
                    text: "Assign supplier: " + (a.bulkTarget || "No supplier")
                }
                Btn {
                    width: 128
                    height: 48
                    primary: true
                    text: "Done"
                    onTapped: componentRoot.app.closeBulkSupplier()
                }
            }
            Label {
                y: 52
                width: 480
                height: 20
                font.pixelSize: 15
                color: "#4a545e"
                text: "Tap a supplier to switch, or assign by category and product."
            }
            Row {
                y: 78
                spacing: 6
                property bool paged: (a.bulkSupplierPages || 1) > 1
                property int shownCount: (a.bulkSuppliers || []).length
                Btn {
                    width: 48
                    height: 48
                    size: 16
                    visible: parent.paged
                    enabled: (a.bulkSupplierPage || 0) > 0
                    text: "<"
                    onTapped: componentRoot.app.turnBulkSuppliers(-1)
                }
                Repeater {
                    model: a.bulkSupplier ? (a.bulkSuppliers || []) : []
                    Btn {
                        width: parent.paged ? (parent.shownCount === 1 ? 210 : 102) : (parent.shownCount === 1 ? 240 : 146)
                        height: 48
                        size: 14
                        selected: !!modelData.on
                        text: modelData.name
                        onTapped: componentRoot.app.selectBulkSupplier(modelData.name)
                    }
                }
                Btn {
                    width: 48
                    height: 48
                    size: 16
                    visible: parent.paged
                    enabled: (a.bulkSupplierPage || 0) + 1 < (a.bulkSupplierPages || 1)
                    text: ">"
                    onTapped: componentRoot.app.turnBulkSuppliers(1)
                }
                Btn {
                    width: parent.paged ? 96 : (parent.shownCount === 0 ? 237 : parent.shownCount === 1 ? 132 : 104)
                    height: 48
                    size: 14
                    selected: a.bulkTarget === ""
                    text: "No supplier"
                    onTapped: componentRoot.app.selectBulkSupplier("")
                }
                Btn {
                    width: parent.paged ? 54 : (parent.shownCount === 0 ? 237 : parent.shownCount === 1 ? 96 : 66)
                    height: 48
                    size: 14
                    text: "New"
                    onTapped: componentRoot.app.editSupplier()
                }
            }
            Row {
                y: 132
                spacing: 8
                Label {
                    width: (a.bulkCatPages || 1) > 1 ? 304 : 480
                    height: 48
                    verticalAlignment: Text.AlignVCenter
                    font.bold: true
                    font.pixelSize: 15
                    color: "#4a545e"
                    text: "By category (assign or clear all)"
                }
                Btn {
                    width: 80
                    height: 48
                    size: 15
                    visible: (a.bulkCatPages || 1) > 1
                    enabled: (a.bulkCatPage || 0) > 0
                    text: "<"
                    onTapped: componentRoot.app.turnBulkCategories(-1)
                }
                Btn {
                    width: 80
                    height: 48
                    size: 15
                    visible: (a.bulkCatPages || 1) > 1
                    enabled: (a.bulkCatPage || 0) + 1 < (a.bulkCatPages || 1)
                    text: ">"
                    onTapped: componentRoot.app.turnBulkCategories(1)
                }
            }
            Grid {
                y: 184
                columns: 2
                spacing: 8
                Repeater {
                    model: a.bulkSupplier ? (a.bulkCategories || []) : []
                    Btn {
                        width: 236
                        height: 48
                        size: 16
                        selected: !!modelData.all
                        text: modelData.name + " (" + modelData.assigned + "/" + modelData.total + ")"
                        onTapped: componentRoot.app.bulkAssignCategory(modelData.name)
                    }
                }
            }
            Label {
                y: 292
                width: 480
                height: 22
                font.bold: true
                font.pixelSize: 15
                color: "#4a545e"
                text: "Individual products"
            }
            Column {
                y: 318
                spacing: 6
                Repeater {
                    model: a.bulkSupplier ? (a.bulkProducts || []) : []
                    Btn {
                        width: 480
                        height: 48
                        size: 16
                        selected: !!modelData.on
                        text: modelData.name + "  \u2014  " + (modelData.supplier || "none")
                        onTapped: componentRoot.app.bulkToggleProduct(modelData.key)
                    }
                }
            }
            Label {
                y: 530
                width: 480
                height: 34
                wrapMode: Text.WordWrap
                maximumLineCount: 2
                elide: Text.ElideRight
                color: "#a3261b"
                font.bold: true
                text: v.message
            }
            Pager {
                y: 568
                buttonWidth: 152
                labelWidth: 160
                barHeight: 64
                page: a.bulkProdPage || 0
                pages: a.bulkProdPages || 1
                onTurned: function(delta) { componentRoot.app.turnBulkProducts(delta) }
            }
        }

        Item {
            y: 64
            width: 480
            height: 560
            visible: detail.busy && !a.correcting && !a.attaching && !a.marking && !a.pickingSupplier && !a.bulkSupplier
            Label {
                font.pixelSize: 30
                text: a.editingTare
                    ? "Default tare (" + (a.unit || "") + "): " + (v.entry || "0")
                    : a.receiving
                        ? "Receive " + (v.entry || "0") + (a.unit ? " " + a.unit : "")
                        : "Price $" + (v.entry || "0")
            }
            Keypad { app: componentRoot.app; y: 52; keyHeight: 64 }
            Btn {
                y: 348; width: 328; height: 64; primary: true
                text: a.editingTare ? "Save tare" : a.receiving ? "Receive stock" : "Save price"
                enabled: a.editingTare ? v.entry !== "" : a.receiving ? v.entry !== "" : !!a.canSavePrice
                reason: a.editingTare ? "Enter a tare" : a.receiving ? "Enter a quantity" : (a.priceHint ? "Price must be over $0" : "Enter a price")
                onTapped: a.editingTare ? componentRoot.app.saveTare() : a.receiving ? componentRoot.app.saveReceive() : componentRoot.app.savePrice()
            }
            Btn { x: 336; y: 348; width: 128; height: 64; text: "Cancel"; onTapped: componentRoot.app.pick(a.key) }
            Label { y: 424; width: 464; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message || (a.pricing ? (a.priceHint || "") : "") }
        }

        Item {
            y: 64
            width: 480
            height: 560
            visible: a.correcting
            Label { font.pixelSize: 28; font.bold: true; text: "New count: " + (v.entry || "0") + (a.unit ? " " + a.unit : "") }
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
                color: a.correctionReason ? "#16202a" : "#a3261b"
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
            Label { y: 500; width: 464; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
        }
    }
    PicturePicker { app: componentRoot.app;
        anchors.fill: parent
        z: 2
        visible: !!a.pictures.open
        pictures: a.pictures
        productName: a.name
        message: v.message
    }
}
