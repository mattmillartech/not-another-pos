pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: deliveryRoot
    required property Controller app
    property var s: deliveryRoot.app.status
    property var a: deliveryRoot.app.admin
    readonly property var d: deliveryRoot.a.delivery || ({})
    readonly property var editing: deliveryRoot.d.editing || null
    readonly property var done: deliveryRoot.d.done || null

    // ----- Two-column workspace (1024x768 touch-first, zero scrolling) -----
    Item {
        anchors.fill: parent
        visible: !deliveryRoot.done

        // Left column: supplier/search/low-stock filters + paged countable products
        Item {
            x: 8
            y: 64
            width: 500
            height: 696

            Row {
                objectName: "deliveryFilters"
                spacing: 6
                Btn {
                    objectName: "deliverySupplierBtn"
                    width: 174
                    height: 54
                    size: 14
                    selected: (deliveryRoot.d.supplier || "") !== ""
                    enabled: !deliveryRoot.d.supplierLocked
                    reason: (deliveryRoot.d.lineCount || 0) > 0 ? "Clear batch to change" : "Cancel entry to change"
                    text: deliveryRoot.d.supplier ? "Supplier: " + deliveryRoot.d.supplier : "All suppliers"
                    onTapped: deliveryRoot.app.picker.openPicker("delivery_supplier")
                }
                Btn {
                    objectName: "deliverySearchBtn"
                    width: 92
                    height: 54
                    size: 14
                    selected: (deliveryRoot.d.search || "") !== ""
                    text: deliveryRoot.d.search ? "Search: " + deliveryRoot.d.search : "Search"
                    onTapped: deliveryRoot.app.delivery.openDeliverySearch()
                }
                Btn {
                    objectName: "deliveryLowStockBtn"
                    width: 148
                    height: 54
                    size: 14
                    warning: true
                    selected: !!deliveryRoot.d.lowStock
                    text: "Low stock (" + (deliveryRoot.d.lowStockCount || 0) + ")"
                    onTapped: deliveryRoot.app.delivery.toggleDeliveryLowStock()
                }
                Btn {
                    objectName: "deliveryClearFiltersBtn"
                    width: 68
                    height: 54
                    size: 14
                    enabled: !!deliveryRoot.d.filtered
                    text: "Clear"
                    onTapped: deliveryRoot.app.delivery.clearDeliveryFilters()
                }
            }

            Column {
                objectName: "deliveryProductList"
                y: 62
                width: 500
                spacing: 8
                Repeater {
                    model: deliveryRoot.d.products || []
                    FocusableCard {
                        id: prodRow
                        required property var modelData
                        width: 500
                        height: 106
                        radius: Theme.radiusLg
                        baseColor: Theme.surface
                        pressedColor: Theme.surfacePressed
                        borderColor: prodRow.modelData.inBatch ? Theme.primary : Theme.border
                        border.width: prodRow.modelData.inBatch ? 2 : 1
                        accessibleName: prodRow.modelData.name || ""
                        accessibleDescription: (prodRow.modelData.stockText || "") + ", " + (prodRow.modelData.costText || "")
                        onTapped: deliveryRoot.app.delivery.editDeliveryQty(prodRow.modelData.key)

                        Label {
                            x: 14
                            y: 14
                            width: 354
                            font.pixelSize: Theme.fontBody
                            font.bold: true
                            maximumLineCount: 2
                            wrapMode: Text.WordWrap
                            elide: Text.ElideRight
                            text: prodRow.modelData.name
                        }

                        Row {
                            x: 14
                            y: 66
                            spacing: 10
                            Rectangle {
                                width: stockPillText.implicitWidth + 18
                                height: 26
                                radius: 13
                                color: prodRow.modelData.outOfStock
                                    ? Theme.dangerSurface
                                    : prodRow.modelData.lowStock
                                        ? Theme.warningSurface
                                        : Theme.surfaceMuted
                                border.color: prodRow.modelData.outOfStock
                                    ? Theme.dangerBorder
                                    : prodRow.modelData.lowStock
                                        ? Theme.warningBorder
                                        : Theme.borderSubtle
                                Label {
                                    id: stockPillText
                                    anchors.centerIn: parent
                                    font.pixelSize: Theme.fontXs
                                    font.bold: true
                                    color: prodRow.modelData.outOfStock
                                        ? Theme.danger
                                        : prodRow.modelData.lowStock
                                            ? Theme.warningText
                                            : Theme.textMuted
                                    text: prodRow.modelData.stockText
                                }
                            }
                            Label {
                                height: 26
                                verticalAlignment: Text.AlignVCenter
                                font.pixelSize: Theme.fontSm
                                color: Theme.textMuted
                                text: prodRow.modelData.costText
                            }
                        }

                        Rectangle {
                            x: 378
                            y: 29
                            width: 108
                            height: 48
                            radius: Theme.radiusMd
                            color: prodRow.modelData.inBatch ? Theme.successSurface : Theme.surfaceMuted
                            border.color: prodRow.modelData.inBatch ? Theme.successBorder : Theme.border
                            Label {
                                anchors.centerIn: parent
                                font.pixelSize: Theme.fontSm
                                font.bold: true
                                color: prodRow.modelData.inBatch ? Theme.successText : Theme.textPrimary
                                text: prodRow.modelData.inBatch ? "\u2713 In batch" : "+ Add"
                            }
                        }
                    }
                }
            }

            Column {
                y: 196
                width: 500
                spacing: 16
                visible: (deliveryRoot.d.products || []).length === 0
                Label {
                    width: 500
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    color: Theme.textSubtle
                    font.pixelSize: Theme.fontTitle
                    text: deliveryRoot.d.filtered ? "No matching counted products" : "No products have Count stock on."
                }
                Btn {
                    anchors.horizontalCenter: parent.horizontalCenter
                    visible: !!deliveryRoot.d.filtered
                    width: 200
                    height: 56
                    text: "Clear filters"
                    onTapped: deliveryRoot.app.delivery.clearDeliveryFilters()
                }
            }

            Pager {
                objectName: "deliveryProductPager"
                y: 632
                buttonWidth: 160
                labelWidth: 164
                barHeight: 64
                page: deliveryRoot.d.productPage || 0
                pages: deliveryRoot.d.productPages || 1
                onTurned: function(delta) { deliveryRoot.app.delivery.turnDeliveryProducts(delta) }
            }
        }

        // Right column: white delivery batch manifest card or inline keypad entry
        Rectangle {
            objectName: "deliveryBatchCard"
            x: 516
            y: 64
            width: 500
            height: 696
            radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.borderSubtle

            // ----- Batch manifest -----
            Item {
                anchors.fill: parent
                visible: !deliveryRoot.editing

                Label {
                    x: 12
                    y: 10
                    width: 334
                    font.pixelSize: Theme.fontLg
                    font.bold: true
                    elide: Text.ElideRight
                    text: deliveryRoot.d.supplier ? "Delivery batch \u00b7 " + deliveryRoot.d.supplier : "Delivery batch"
                }
                Label {
                    x: 12
                    y: 38
                    width: 334
                    font.pixelSize: Theme.fontSm
                    color: Theme.textMuted
                    elide: Text.ElideRight
                    text: (deliveryRoot.d.lineCount || 0) === 1
                        ? "1 item ready to receive"
                        : (deliveryRoot.d.lineCount || 0) + " items ready to receive"
                }
                Btn {
                    objectName: "clearDeliveryBatchBtn"
                    x: 356
                    y: 12
                    width: 132
                    height: 48
                    size: 15
                    enabled: !!deliveryRoot.d.canReceive
                    text: "Clear batch"
                    onTapped: deliveryRoot.app.delivery.clearDeliveryBatch()
                }

                Rectangle { x: 12; y: 68; width: 476; height: 1; color: Theme.divider }

                Column {
                    objectName: "deliveryBatchLines"
                    x: 12
                    y: 76
                    width: 476
                    spacing: 8
                    Repeater {
                        model: deliveryRoot.d.lines || []
                        Rectangle {
                            id: lineCard
                            required property var modelData
                            width: 476
                            height: 112
                            radius: Theme.radiusMd
                            color: Theme.surfaceMuted
                            border.color: Theme.borderSubtle

                            Label {
                                x: 10
                                y: 4
                                width: 404
                                height: 48
                                verticalAlignment: Text.AlignVCenter
                                font.pixelSize: Theme.fontMd
                                font.bold: true
                                maximumLineCount: 2
                                wrapMode: Text.WordWrap
                                elide: Text.ElideRight
                                text: lineCard.modelData.name
                            }
                            Btn {
                                x: 422
                                y: 4
                                width: 48
                                height: 48
                                size: 20
                                text: "\u00d7"
                                onTapped: deliveryRoot.app.delivery.removeDeliveryLine(lineCard.modelData.key)
                            }
                            Btn {
                                x: 10
                                y: 56
                                width: 116
                                height: 48
                                size: 15
                                text: "Qty " + lineCard.modelData.qtyText
                                onTapped: deliveryRoot.app.delivery.editDeliveryQty(lineCard.modelData.key)
                            }
                            Btn {
                                x: 132
                                y: 56
                                width: 206
                                height: 48
                                size: 15
                                text: "Cost " + lineCard.modelData.costText
                                badgeText: lineCard.modelData.costUpdated ? "Updated" : ""
                                badgeColor: Theme.successSurface
                                badgeTextColor: Theme.successText
                                onTapped: deliveryRoot.app.delivery.editDeliveryCost(lineCard.modelData.key)
                            }
                            Label {
                                x: 344
                                y: 58
                                width: 122
                                horizontalAlignment: Text.AlignRight
                                font.pixelSize: Theme.fontXs
                                color: Theme.textMuted
                                text: "Line total"
                            }
                            Label {
                                x: 344
                                y: 76
                                width: 122
                                horizontalAlignment: Text.AlignRight
                                font.pixelSize: Theme.fontBody
                                font.bold: true
                                fontSizeMode: Text.HorizontalFit
                                minimumPixelSize: 13
                                text: lineCard.modelData.lineTotalText
                            }
                        }
                    }
                }

                Label {
                    x: 24
                    y: 214
                    width: 452
                    visible: (deliveryRoot.d.lineCount || 0) === 0
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    color: Theme.textSubtle
                    font.pixelSize: Theme.fontBody
                    text: "No items in this delivery batch yet.\nTap any counted product on the left to add it."
                }

                Pager {
                    objectName: "deliveryBatchPager"
                    x: 12
                    y: 438
                    buttonWidth: 140
                    labelWidth: 180
                    barHeight: 48
                    page: deliveryRoot.d.batchPage || 0
                    pages: deliveryRoot.d.batchPages || 1
                    onTurned: function(delta) { deliveryRoot.app.delivery.turnDeliveryBatch(delta) }
                }

                Rectangle { x: 12; y: 492; width: 476; height: 1; color: Theme.divider }

                Label {
                    x: 12
                    y: 498
                    width: 310
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    text: "Total delivery value"
                }
                Label {
                    x: 12
                    y: 522
                    width: 310
                    font.pixelSize: Theme.fontSm
                    font.bold: !!deliveryRoot.s.message
                    color: deliveryRoot.s.message ? Theme.danger : Theme.textMuted
                    elide: Text.ElideRight
                    text: deliveryRoot.s.message || deliveryRoot.d.summaryNote || ""
                }
                Label {
                    objectName: "deliveryTotalValue"
                    x: 326
                    y: 500
                    width: 162
                    height: 44
                    horizontalAlignment: Text.AlignRight
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Theme.fontH2
                    font.bold: true
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 18
                    text: deliveryRoot.d.total || "$0.00"
                }

                Btn {
                    objectName: "receiveBatchBtn"
                    x: 12
                    y: 556
                    width: 476
                    height: 64
                    primary: true
                    size: 18
                    enabled: !!deliveryRoot.d.canReceive
                    reason: "Add at least one item"
                    text: deliveryRoot.d.lineCount
                        ? "Receive batch (" + deliveryRoot.d.lineCount + (deliveryRoot.d.lineCount === 1 ? " item)" : " items)")
                        : "Receive batch"
                    onTapped: deliveryRoot.app.delivery.receiveDeliveryBatch(false)
                }
                Btn {
                    objectName: "receiveAndPayoutBtn"
                    x: 12
                    y: 628
                    width: 476
                    height: 52
                    size: 16
                    enabled: !!deliveryRoot.d.canReceive
                    text: "Receive & record payout"
                    onTapped: deliveryRoot.app.delivery.receiveDeliveryBatch(true)
                }
            }

            // ----- Inline keypad entry for quantity or unit cost -----
            Item {
                objectName: "deliveryKeypadPanel"
                x: 12
                y: 12
                width: 476
                height: 672
                visible: !!deliveryRoot.editing

                Label {
                    width: 476
                    font.pixelSize: Theme.fontTitle
                    font.bold: true
                    elide: Text.ElideRight
                    text: deliveryRoot.editing ? deliveryRoot.editing.title : ""
                }
                Label {
                    y: 34
                    width: 476
                    font.pixelSize: Theme.fontSm
                    color: Theme.textMuted
                    elide: Text.ElideRight
                    text: deliveryRoot.editing ? deliveryRoot.editing.subtitle : ""
                }
                Label {
                    objectName: "deliveryKeypadReadout"
                    y: 64
                    width: 476
                    font.pixelSize: Theme.fontDisplaySm
                    font.bold: true
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 20
                    text: deliveryRoot.editing ? deliveryRoot.editing.readout : ""
                }
                Keypad {
                    app: deliveryRoot.app
                    y: 124
                    keyHeight: 68
                    allowDecimal: !!(deliveryRoot.editing && deliveryRoot.editing.allowDecimal)
                }
                Btn {
                    x: 0
                    y: 440
                    width: 144
                    height: 64
                    text: "Cancel"
                    onTapped: deliveryRoot.app.delivery.cancelDeliveryEntry()
                }
                Btn {
                    objectName: "deliveryKeypadSaveBtn"
                    x: 152
                    y: 440
                    width: 324
                    height: 64
                    primary: true
                    text: deliveryRoot.editing ? deliveryRoot.editing.saveLabel : "Save"
                    enabled: !!(deliveryRoot.editing && deliveryRoot.editing.canSave)
                    reason: deliveryRoot.editing ? deliveryRoot.editing.reason : ""
                    onTapped: deliveryRoot.app.delivery.saveDeliveryEntry()
                }
                Label {
                    y: 516
                    width: 476
                    wrapMode: Text.WordWrap
                    color: Theme.danger
                    font.bold: true
                    text: deliveryRoot.s.message || (deliveryRoot.editing ? deliveryRoot.editing.hint : "")
                }
            }
        }
    }

    // ----- Batch confirmation screen -----
    Item {
        objectName: "deliveryDoneView"
        y: 64
        width: 1024
        height: 696
        visible: !!deliveryRoot.done

        Rectangle {
            x: 162
            y: 16
            width: 700
            height: 664
            radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.borderSubtle

            Rectangle {
                x: 20
                y: 20
                width: 660
                height: 84
                radius: Theme.radiusMd
                color: Theme.successSurface
                border.color: Theme.successBorder
                Label {
                    x: 16
                    y: 12
                    width: 628
                    font.pixelSize: Theme.fontH2
                    font.bold: true
                    color: Theme.successText
                    text: "Delivery received"
                }
                Label {
                    x: 16
                    y: 50
                    width: 628
                    font.pixelSize: Theme.fontMd
                    color: Theme.textPrimary
                    elide: Text.ElideRight
                    text: {
                        if (!deliveryRoot.done) return ""
                        const parts = []
                        if (deliveryRoot.done.supplier) parts.push(deliveryRoot.done.supplier)
                        const n = deliveryRoot.done.lineCount || 0
                        parts.push(n === 1 ? "1 item received" : n + " items received")
                        const c = deliveryRoot.done.costUpdates || 0
                        if (c > 0) parts.push(c === 1 ? "1 unit cost updated" : c + " unit costs updated")
                        return parts.join("  \u00b7  ")
                    }
                }
            }

            Label {
                x: 24
                y: 122
                width: 360
                font.pixelSize: Theme.fontLg
                font.bold: true
                text: "Total delivery value"
            }
            Label {
                x: 24
                y: 146
                width: 370
                visible: !!(deliveryRoot.done && !deliveryRoot.done.valuationComplete)
                font.pixelSize: Theme.fontXs
                color: Theme.warningText
                elide: Text.ElideRight
                text: "Missing unit cost \u2014 enter payout amount manually"
            }
            Label {
                objectName: "deliveryDoneTotal"
                x: 400
                y: 112
                width: 276
                horizontalAlignment: Text.AlignRight
                font.pixelSize: Theme.fontDisplaySm
                font.bold: true
                text: deliveryRoot.done ? deliveryRoot.done.total : "$0.00"
            }

            Rectangle { x: 20; y: 168; width: 660; height: 1; color: Theme.divider }

            Column {
                x: 24
                y: 180
                width: 652
                spacing: 6
                Repeater {
                    model: deliveryRoot.done ? deliveryRoot.done.lines : []
                    Item {
                        id: doneLine
                        required property var modelData
                        width: 652
                        height: 48
                        Label {
                            x: 0
                            y: 0
                            width: 320
                            height: 48
                            verticalAlignment: Text.AlignVCenter
                            font.pixelSize: Theme.fontMd
                            font.bold: true
                            elide: Text.ElideRight
                            text: doneLine.modelData.name
                        }
                        Label {
                            x: 328
                            y: 0
                            width: 92
                            height: 48
                            verticalAlignment: Text.AlignVCenter
                            horizontalAlignment: Text.AlignRight
                            font.pixelSize: Theme.fontMd
                            color: Theme.textSecondary
                            text: doneLine.modelData.qtyText
                        }
                        Label {
                            x: 428
                            y: 0
                            width: 110
                            height: 48
                            verticalAlignment: Text.AlignVCenter
                            horizontalAlignment: Text.AlignRight
                            font.pixelSize: Theme.fontSm
                            font.bold: !!doneLine.modelData.costUpdated
                            color: doneLine.modelData.costUpdated ? Theme.successText : Theme.textMuted
                            text: doneLine.modelData.costText + (doneLine.modelData.costUpdated ? " (new)" : "")
                        }
                        Label {
                            x: 544
                            y: 0
                            width: 108
                            height: 48
                            verticalAlignment: Text.AlignVCenter
                            horizontalAlignment: Text.AlignRight
                            font.pixelSize: Theme.fontMd
                            font.bold: true
                            text: doneLine.modelData.lineTotalText
                        }
                        Rectangle { x: 0; y: 47; width: 652; height: 1; color: Theme.divider }
                    }
                }
            }

            Label {
                x: 24
                y: 512
                width: 652
                visible: !!(deliveryRoot.done && deliveryRoot.done.moreLines > 0)
                font.pixelSize: Theme.fontSm
                color: Theme.textMuted
                text: deliveryRoot.done
                    ? ("and " + deliveryRoot.done.moreLines + (deliveryRoot.done.moreLines === 1 ? " more item" : " more items"))
                    : ""
            }

            Btn {
                objectName: "deliveryDoneRecordPayoutBtn"
                x: 20
                y: 580
                width: 324
                height: 64
                size: 18
                text: "Record payout"
                onTapped: deliveryRoot.app.delivery.deliveryRecordPayout()
            }
            Btn {
                objectName: "deliveryDoneBtn"
                x: 356
                y: 580
                width: 324
                height: 64
                primary: true
                size: 18
                text: "Done"
                onTapped: deliveryRoot.app.delivery.closeDelivery()
            }
        }
    }
}
