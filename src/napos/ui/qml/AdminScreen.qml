import QtQuick

Item {
    id: componentRoot
    required property var app
    property var v: componentRoot.app.view
    property var a: v.admin
    Item {
        anchors.fill: parent
        visible: !a.pictures.open

    Header { app: componentRoot.app; title: "ADMIN  \u00b7  Products"; admin: true; bannerRight: 840 }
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
            width: 224
            height: 40
            size: 16
            selected: a.search !== ""
            text: a.search ? "Search: " + a.search : "Search"
            onTapped: componentRoot.app.openAdminSearch()
        }
        Btn {
            width: 180
            height: 40
            size: 16
            selected: a.categoryFilter !== "" || !!a.pickingAdminCategory
            text: (a.categoryFilter || "All categories") + " \u25be"
            onTapped: componentRoot.app.toggleAdminCategoryPicker()
        }
        Btn {
            width: 80
            height: 40
            size: 16
            enabled: a.filtered
            text: "Clear"
            onTapped: componentRoot.app.clearAdminFilters()
        }
    }
    Row {
        objectName: "adminCategoryChips"
        x: 8
        y: 172
        spacing: 6
        visible: !a.pickingAdminCategory
        Repeater {
            model: a.adminCategoryChips
            Btn {
                width: Math.floor((500 - (a.adminCategoryChips.length - 1) * 6) / Math.max(1, a.adminCategoryChips.length))
                height: 36
                size: 14
                selected: modelData.on
                text: modelData.label
                onTapped: modelData.more ? componentRoot.app.toggleAdminCategoryPicker() : componentRoot.app.setAdminCategory(modelData.value)
            }
        }
    }
    Column {
        objectName: "adminProductList"
        x: 8
        y: 214
        spacing: 4
        visible: !a.pickingAdminCategory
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
    Item {
        objectName: "adminCategoryPicker"
        x: 8
        y: 172
        width: 500
        height: 588
        visible: !!a.pickingAdminCategory
        Btn {
            width: 500
            height: 48
            size: 17
            selected: a.categoryFilter === ""
            text: "All categories"
            onTapped: componentRoot.app.setAdminCategory("")
        }
        Grid {
            y: 56
            columns: 2
            spacing: 8
            Repeater {
                model: a.pickingAdminCategory ? a.adminCategoryChoices : []
                Btn {
                    width: 246
                    height: 48
                    size: 17
                    selected: a.categoryFilter === modelData
                    text: modelData
                    onTapped: componentRoot.app.setAdminCategory(modelData)
                }
            }
        }
        Pager {
            y: 524
            visible: a.adminCategoryPages > 1
            buttonWidth: 112
            labelWidth: 120
            barHeight: 64
            page: a.adminCategoryPage
            pages: a.adminCategoryPages
            onTurned: function(delta) { componentRoot.app.turnAdminCategories(delta) }
        }
        Btn {
            x: a.adminCategoryPages > 1 ? 372 : 0
            y: 524
            width: a.adminCategoryPages > 1 ? 128 : 500
            height: 64
            text: "Close"
            onTapped: componentRoot.app.toggleAdminCategoryPicker()
        }
    }
    Column {
        x: 8
        y: 280
        width: 500
        spacing: 16
        visible: !a.pickingAdminCategory && a.list.length === 0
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
        visible: !detail.busy && !a.pickingAdminCategory && v.message !== ""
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
        visible: !a.pickingAdminCategory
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
        height: 630
        property bool busy: a.pricing || a.receiving || a.correcting || !!a.editingTare || !!a.attaching || !!a.marking || !!a.pickingCategory || !!a.pickingGroup
        id: detail
        Rectangle {
            x: 0
            y: 2
            width: 48
            height: 48
            radius: 6
            color: "white"
            border.color: "#8b949e"
            visible: !detail.busy && !!a.key && !!a.picture
            Image {
                anchors.fill: parent
                anchors.margins: 2
                source: a.picture || ""
                fillMode: Image.PreserveAspectFit
            }
        }
        Label {
            x: (!detail.busy && !!a.key && !!a.picture) ? 56 : 0
            y: 0
            height: 52
            verticalAlignment: Text.AlignVCenter
            width: (detail.busy || !a.key) ? 480 : !a.picture ? 272 : a.confirmingRemovePicture ? 108 : 132
            wrapMode: Text.WordWrap
            maximumLineCount: 2
            elide: Text.ElideRight
            font.pixelSize: 22
            fontSizeMode: Text.Fit
            minimumPixelSize: 14
            font.bold: true
            text: a.newName ? ("New: " + a.newName + (a.newBarcode ? " (" + a.newBarcode + ")" : "")) : a.attaching && !a.attachPicked ? "Pick a product on the left" : a.name
        }
        Btn {
            x: 278; y: 2; width: 118; height: 48; size: 15
            visible: !detail.busy && !!a.key && !a.picture
            text: "Add picture"
            onTapped: componentRoot.app.openPictures()
        }
        Btn {
            x: 194; y: 2; width: 78; height: 48; size: 15
            visible: !detail.busy && !!a.key && !!a.picture && !a.confirmingRemovePicture
            text: "Picture"
            onTapped: componentRoot.app.openPictures()
        }
        Btn {
            x: 278; y: 2; width: 118; height: 48; size: 15
            danger: true
            visible: !detail.busy && !!a.key && !!a.picture && !a.confirmingRemovePicture
            text: "Remove picture"
            onTapped: componentRoot.app.askRemovePicture()
        }
        // Keep it takes the exact slot of Remove picture, so a double tap keeps the photo.
        Btn {
            x: 170; y: 2; width: 102; height: 48; size: 15
            danger: true
            selected: true
            visible: !detail.busy && !!a.key && !!a.picture && !!a.confirmingRemovePicture
            text: "Remove it"
            onTapped: componentRoot.app.confirmRemovePicture()
        }
        Btn {
            x: 278; y: 2; width: 118; height: 48; size: 15
            visible: !detail.busy && !!a.key && !!a.picture && !!a.confirmingRemovePicture
            text: "Keep it"
            onTapped: componentRoot.app.cancelRemovePicture()
        }
        Btn { x: 402; y: 2; width: 78; height: 48; size: 15; visible: !detail.busy && !!a.key; text: "Rename"; onTapped: componentRoot.app.renameProduct() }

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
                Btn { width: 156; height: 48; size: 17; text: "Category: " + a.category + " \u25be"; onTapped: componentRoot.app.openCategoryPicker() }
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
                Btn { width: a.weighed ? 156 : 232; height: 48; size: 16; text: "Group: " + (a.groupName || "none") + " \u25be"; onTapped: componentRoot.app.openGroupPicker() }
                Btn { width: a.weighed ? 156 : 240; height: 48; size: 16; text: "Size: " + (a.sizeLabel || "none"); onTapped: componentRoot.app.editSize() }
                Btn { width: 152; height: 48; size: 16; visible: !!a.weighed; text: "Default tare: " + (a.tareText || "none"); onTapped: componentRoot.app.editTare() }
            }
            Row {
                spacing: 8
                Btn { width: a.counted ? 232 : 480; height: 48; size: 16; text: "Supplier: " + (a.supplier || "none"); onTapped: componentRoot.app.editSupplier() }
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
            objectName: "productCategoryPicker"
            y: 64
            width: 480
            height: 560
            visible: !!a.pickingCategory
            Label {
                width: 480
                wrapMode: Text.WordWrap
                text: "Choose a category for " + a.name
            }
            Grid {
                y: 36
                columns: 2
                spacing: 8
                Repeater {
                    model: a.pickingCategory ? a.categoryChoices : []
                    Btn {
                        width: 236
                        height: 48
                        size: 17
                        selected: modelData === a.category
                        text: modelData
                        onTapped: componentRoot.app.setCategory(modelData)
                    }
                }
            }
            Pager {
                y: 380
                visible: a.categoryPages > 1
                buttonWidth: 140
                labelWidth: 184
                barHeight: 48
                page: a.categoryPage
                pages: a.categoryPages
                onTurned: function(delta) { componentRoot.app.turnCategoryPicker(delta) }
            }
            Row {
                y: 440
                spacing: 8
                Btn { width: 328; height: 56; primary: true; text: "New category"; onTapped: componentRoot.app.newCategory() }
                Btn { width: 144; height: 56; text: "Cancel"; onTapped: componentRoot.app.closeCategoryPicker() }
            }
            Label { y: 504; width: 480; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
        }

        Item {
            objectName: "productGroupPicker"
            y: 64
            width: 480
            height: 560
            visible: !!a.pickingGroup
            Label {
                width: 480
                wrapMode: Text.WordWrap
                text: "Choose a group for " + a.name + ". Products in the same group share one sale-screen tile."
            }
            Btn {
                y: 52
                width: 480
                height: 48
                selected: !a.groupName
                text: "No group"
                onTapped: componentRoot.app.setGroup("")
            }
            Grid {
                y: 108
                columns: 2
                spacing: 8
                Repeater {
                    model: a.pickingGroup ? a.groupChoices : []
                    Btn {
                        width: 236
                        height: 48
                        size: 17
                        selected: modelData === a.groupName
                        text: modelData
                        onTapped: componentRoot.app.setGroup(modelData)
                    }
                }
            }
            Pager {
                y: 388
                visible: a.groupPages > 1
                buttonWidth: 140
                labelWidth: 184
                barHeight: 48
                page: a.groupPage
                pages: a.groupPages
                onTurned: function(delta) { componentRoot.app.turnGroupPicker(delta) }
            }
            Row {
                y: 444
                spacing: 8
                Btn { width: 328; height: 56; primary: true; text: "New group"; onTapped: componentRoot.app.newGroup() }
                Btn { width: 144; height: 56; text: "Cancel"; onTapped: componentRoot.app.closeGroupPicker() }
            }
            Label { y: 508; width: 480; wrapMode: Text.WordWrap; color: "#a3261b"; font.bold: true; text: v.message }
        }

        Item {
            y: 64
            width: 480
            height: 560
            visible: detail.busy && !a.correcting && !a.attaching && !a.marking && !a.pickingCategory && !a.pickingGroup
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
    }
    PicturePicker { app: componentRoot.app;
        anchors.fill: parent
        z: 2
        visible: !!a.pictures.open
        pictures: a.pictures
        productName: a.name
        hasPicture: !!a.picture
        confirmingRemove: !!a.confirmingRemovePicture
        message: v.message
    }
}
