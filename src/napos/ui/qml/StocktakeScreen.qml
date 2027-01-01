pragma ComponentBehavior: Bound
import QtQuick

// Resumable batch stocktake session and variance review screen.
Item {
    id: screen
    required property Controller app
    property var st: screen.app.stocktake.view
    property var status: screen.app.status
    property var editing: st.editing || ({})
    property var pickerData: st.picker || ({})
    readonly property string backTarget: topBar.backText

    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Stocktake"
        backText: screen.pickerData.open ? "Stocktake" : (screen.st.active && screen.editing.open ? "Stocktake" : "Admin")
        onBack: {
            if (screen.pickerData.open) screen.app.picker.closePicker()
            else if (screen.st.active && screen.editing.open) screen.app.stocktake.stocktakeCancelEdit()
            else screen.app.go("admin_home")
        }
    }

    // ===== Start / Resume landing view =====
    Item {
        visible: !screen.st.active && !screen.pickerData.open
        x: 0
        y: 64
        width: 1024
        height: 704

        // Left column: active drafts to resume
        Item {
            x: 8
            y: 4
            width: 520
            height: 692
            Label {
                x: 4
                y: 0
                width: 512
                height: 36
                verticalAlignment: Text.AlignVCenter
                font.pixelSize: Theme.fontTitle
                font.bold: true
                text: "Open drafts"
            }
            Rectangle {
                y: 44
                width: 520
                height: 556
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle
                border.width: 1

                Label {
                    x: 20
                    y: 24
                    width: 480
                    visible: (screen.st.drafts || []).length === 0
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontBody
                    color: Theme.textMuted
                    text: "No open stocktake drafts. Choose a scope on the right to start a new count."
                }

                Column {
                    x: 12
                    y: 12
                    spacing: 12
                    Repeater {
                        model: screen.st.drafts || []
                        ListRow {
                            id: draftRow
                            required property var modelData
                            required property int index
                            width: 496
                            height: 124
                            onTapped: screen.app.stocktake.stocktakeResume(draftRow.modelData.id)
                            Column {
                                x: 14
                                width: 320
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 6
                                Label {
                                    width: parent.width
                                    elide: Text.ElideRight
                                    font.pixelSize: Theme.fontLg
                                    font.bold: true
                                    color: Theme.textPrimary
                                    text: draftRow.modelData.title
                                }
                                Label {
                                    width: parent.width
                                    elide: Text.ElideRight
                                    font.pixelSize: Theme.fontMd
                                    color: Theme.textSecondary
                                    text: draftRow.modelData.progress
                                }
                                Label {
                                    width: parent.width
                                    elide: Text.ElideRight
                                    font.pixelSize: Theme.fontSm
                                    color: Theme.textMuted
                                    text: "Updated " + draftRow.modelData.updated
                                }
                            }
                            Btn {
                                x: 352
                                anchors.verticalCenter: parent.verticalCenter
                                width: 132
                                height: 64
                                primary: draftRow.index === 0
                                text: "Resume"
                                onTapped: screen.app.stocktake.stocktakeResume(draftRow.modelData.id)
                            }
                        }
                    }
                }
            }

            Pager {
                x: 0
                y: 616
                barHeight: 64
                buttonWidth: 160
                labelWidth: 184
                visible: (screen.st.draftPages || 1) > 1
                page: screen.st.draftPage || 0
                pages: screen.st.draftPages || 1
                onTurned: function(delta) { screen.app.stocktake.stocktakeDraftTurn(delta) }
            }
        }

        // Right column: start a scoped stocktake
        Rectangle {
            x: 544
            y: 48
            width: 472
            height: 556
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            border.width: 1

            Label {
                x: 16
                y: 16
                width: 440
                font.pixelSize: Theme.fontTitle
                font.bold: true
                text: "Start new stocktake"
            }
            Label {
                x: 16
                y: 50
                width: 440
                font.pixelSize: Theme.fontMd
                color: Theme.textMuted
                text: "Choose which counted products to include:"
            }

            Column {
                x: 16
                y: 88
                spacing: 12
                Btn {
                    width: 440
                    height: 60
                    selected: screen.st.scopeKind === "all"
                    text: "All counted products"
                    rightText: (screen.st.countedTotal || 0) + " items"
                    onTapped: screen.app.stocktake.stocktakeSelectAll()
                }
                Btn {
                    width: 440
                    height: 60
                    selected: screen.st.scopeKind === "category"
                    text: "By category"
                    rightText: screen.st.scopeKind === "category" ? (screen.st.scopeValue || "") : "Choose \u203a"
                    onTapped: screen.app.stocktake.stocktakePickScope("category")
                }
                Btn {
                    width: 440
                    height: 60
                    selected: screen.st.scopeKind === "supplier"
                    text: "By supplier"
                    rightText: screen.st.scopeKind === "supplier" ? (screen.st.scopeValue || "") : "Choose \u203a"
                    onTapped: screen.app.stocktake.stocktakePickScope("supplier")
                }
            }

            Rectangle {
                x: 16
                y: 312
                width: 440
                height: 76
                radius: Theme.radiusMd
                color: Theme.surfaceMuted
                border.color: Theme.divider
                border.width: 1
                Column {
                    x: 14
                    width: 412
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 4
                    Label {
                        width: parent.width
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontMd
                        font.bold: true
                        text: "Scope: " + (screen.st.scopeLabel || "All counted products")
                    }
                    Label {
                        width: parent.width
                        font.pixelSize: Theme.fontMd
                        color: Theme.textMuted
                        text: (screen.st.matchingCount || 0) + " counted " + ((screen.st.matchingCount || 0) === 1 ? "product" : "products")
                    }
                }
            }

            Label {
                x: 16
                y: 400
                width: 440
                height: 64
                verticalAlignment: Text.AlignVCenter
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontMd
                font.bold: true
                color: screen.status.messageGood ? Theme.primary : Theme.danger
                text: screen.status.message || ""
            }

            Btn {
                x: 16
                y: 476
                width: 440
                height: 64
                primary: true
                size: Theme.fontLg
                text: "Start stocktake"
                enabled: !!screen.st.canStart
                reason: screen.st.startReason || ""
                onTapped: screen.app.stocktake.stocktakeStart()
            }
        }
    }

    // ===== Active Draft & Variance Review view =====
    Item {
        visible: !!screen.st.active && !screen.pickerData.open
        x: 0
        y: 64
        width: 1024
        height: 704

        // Full-Width Session Bar
        Rectangle {
            x: 8
            y: 0
            width: 1008
            height: 60
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            border.width: 1

            Label {
                x: 16
                width: 572
                height: 60
                verticalAlignment: Text.AlignVCenter
                elide: Text.ElideRight
                font.pixelSize: Theme.fontBody
                font.bold: true
                color: Theme.textPrimary
                text: screen.st.headerText || ""
            }
            Btn {
                x: 596
                y: 6
                width: 248
                height: 48
                size: Theme.fontMd
                text: "Scan barcode"
                enabled: !screen.editing.open
                onTapped: screen.app.stocktake.stocktakeScanInput()
            }
            Btn {
                x: 852
                y: 6
                width: 148
                height: 48
                size: Theme.fontMd
                text: "Pause draft"
                enabled: !screen.editing.open
                onTapped: screen.app.stocktake.stocktakePause()
            }
        }

        // Left Column (600 px): Filters + Paged Variance Table + Pager
        Item {
            x: 8
            y: 68
            width: 600
            height: 628

            // Filter Row
            Row {
                x: 0
                y: 0
                spacing: 8
                Btn {
                    width: 148
                    height: 48
                    size: Theme.fontMd
                    selected: screen.st.filter === "all"
                    text: "All (" + (screen.st.allCount || 0) + ")"
                    onTapped: screen.app.stocktake.stocktakeFilter("all")
                }
                Btn {
                    width: 212
                    height: 48
                    size: Theme.fontMd
                    selected: screen.st.filter === "variances"
                    text: "Variances (" + (screen.st.varianceCount || 0) + ")"
                    onTapped: screen.app.stocktake.stocktakeFilter("variances")
                }
                Btn {
                    width: 224
                    height: 48
                    size: Theme.fontMd
                    selected: screen.st.filter === "uncounted"
                    text: "Uncounted (" + (screen.st.uncountedCount || 0) + ")"
                    onTapped: screen.app.stocktake.stocktakeFilter("uncounted")
                }
            }

            // Paged White Table
            Rectangle {
                x: 0
                y: 56
                width: 600
                height: 492
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle
                border.width: 1
                clip: true

                // Header Row
                Rectangle {
                    width: 600
                    height: 40
                    color: Theme.surfaceMuted
                    Label { x: 12; width: 216; height: 40; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary; text: "Product" }
                    Label { x: 232; width: 84; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary; text: "Expected" }
                    Label { x: 320; width: 84; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary; text: "Counted" }
                    Label { x: 408; width: 84; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary; text: "Variance" }
                    Label { x: 496; width: 92; height: 40; horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontSm; font.bold: true; color: Theme.textSecondary; text: "Cost" }
                }
                Rectangle { y: 40; width: 600; height: 1; color: Theme.divider }

                Label {
                    x: 16
                    y: 72
                    width: 568
                    visible: (screen.st.rows || []).length === 0
                    font.pixelSize: Theme.fontBody
                    color: Theme.textMuted
                    text: screen.st.filter === "variances" ? "No variances yet." : screen.st.filter === "uncounted" ? "All items have been counted." : "No items in this stocktake."
                }

                Column {
                    y: 41
                    Repeater {
                        model: screen.st.rows || []
                        ListRow {
                            id: itemRow
                            required property var modelData
                            required property int index
                            width: 600
                            height: 75
                            radius: 0
                            bordered: false
                            selected: !!(screen.editing.open && screen.editing.key === itemRow.modelData.key)
                            baseColor: itemRow.index % 2 ? Theme.surfaceMuted : Theme.surface
                            onTapped: screen.app.stocktake.stocktakeEditLine(itemRow.modelData.key)

                            Column {
                                x: 12
                                width: 216
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 2
                                Label {
                                    width: parent.width
                                    elide: Text.ElideRight
                                    font.pixelSize: Theme.fontMd
                                    font.bold: true
                                    color: Theme.textPrimary
                                    text: itemRow.modelData.name
                                }
                                Label {
                                    visible: !!itemRow.modelData.driftNote
                                    width: parent.width
                                    elide: Text.ElideRight
                                    font.pixelSize: Theme.fontXs
                                    font.bold: true
                                    color: Theme.warningText
                                    text: itemRow.modelData.driftNote
                                }
                            }
                            Label {
                                x: 232; width: 84; height: 75
                                horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                                font.pixelSize: Theme.fontMd
                                text: itemRow.modelData.expected
                            }
                            Label {
                                x: 320; width: 84; height: 75
                                horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                                font.pixelSize: Theme.fontMd
                                font.bold: !!itemRow.modelData.isCounted
                                color: itemRow.modelData.isCounted ? Theme.textPrimary : Theme.textMuted
                                text: itemRow.modelData.counted
                            }
                            Label {
                                x: 408; width: 84; height: 75
                                horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                                font.pixelSize: Theme.fontMd
                                font.bold: !!itemRow.modelData.hasVariance
                                color: itemRow.modelData.varianceNegative ? Theme.danger : itemRow.modelData.variancePositive ? Theme.primary : Theme.textPrimary
                                text: itemRow.modelData.variance
                            }
                            Label {
                                x: 496; width: 92; height: 75
                                horizontalAlignment: Text.AlignRight; verticalAlignment: Text.AlignVCenter
                                font.pixelSize: Theme.fontMd
                                font.bold: !!(itemRow.modelData.costNegative || itemRow.modelData.costPositive)
                                color: itemRow.modelData.costNegative ? Theme.danger : itemRow.modelData.costPositive ? Theme.primary : Theme.textPrimary
                                text: itemRow.modelData.cost
                            }
                            Rectangle {
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.bottom: parent.bottom
                                height: 1
                                color: Theme.divider
                            }
                        }
                    }
                }
            }

            // Paging Bar
            Pager {
                x: 0
                y: 560
                barHeight: 56
                buttonWidth: 168
                labelWidth: 248
                page: screen.st.page || 0
                pages: screen.st.pages || 1
                onTurned: function(delta) { screen.app.stocktake.stocktakeTurn(delta) }
            }
        }

        // Right Column (400 px): Review & Commit OR Keypad Entry
        Item {
            x: 616
            y: 68
            width: 400
            height: 628

            // --- Review & Commit Panel ---
            Item {
                anchors.fill: parent
                visible: !screen.editing.open

                // Session Variance Summary Card
                Rectangle {
                    id: summaryCard
                    x: 0
                    y: 0
                    width: 400
                    height: screen.st.missingCostNote ? 168 : 148
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.borderSubtle
                    border.width: 1

                    Label {
                        x: 16
                        y: 12
                        width: 368
                        font.pixelSize: Theme.fontLg
                        font.bold: true
                        text: "Session variance"
                    }
                    Rectangle { x: 16; y: 42; width: 368; height: 1; color: Theme.divider }

                    Label { x: 16; y: 50; width: 200; font.pixelSize: Theme.fontMd; color: Theme.textSecondary; text: "Items changed:" }
                    Label { x: 220; y: 50; width: 164; horizontalAlignment: Text.AlignRight; font.pixelSize: Theme.fontBody; font.bold: true; text: String(screen.st.itemsChanged || 0) }

                    Label { x: 16; y: 80; width: 200; font.pixelSize: Theme.fontMd; color: Theme.textSecondary; text: "Net units:" }
                    Label {
                        x: 220; y: 80; width: 164
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: Theme.fontBody; font.bold: true
                        color: screen.st.netUnitsNegative ? Theme.danger : screen.st.netUnitsPositive ? Theme.primary : Theme.textPrimary
                        text: screen.st.netUnits || "0"
                    }

                    Label { x: 16; y: 110; width: 200; font.pixelSize: Theme.fontMd; color: Theme.textSecondary; text: "Cost impact:" }
                    Label {
                        x: 220; y: 110; width: 164
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: Theme.fontBody; font.bold: true
                        color: screen.st.costNegative ? Theme.danger : screen.st.costPositive ? Theme.primary : Theme.textPrimary
                        text: screen.st.costImpact || "$0.00"
                    }

                    Label {
                        visible: !!screen.st.missingCostNote
                        x: 16; y: 140; width: 368
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontXs
                        color: Theme.textMuted
                        text: screen.st.missingCostNote || ""
                    }
                }

                // Live Stock Drift Warning
                Rectangle {
                    id: driftBanner
                    visible: !!screen.st.driftWarning
                    x: 0
                    y: summaryCard.height + 8
                    width: 400
                    height: 52
                    radius: Theme.radiusMd
                    color: Theme.warningSurface
                    border.color: Theme.warningBorder
                    border.width: 1
                    Label {
                        anchors.fill: parent
                        anchors.margins: 8
                        verticalAlignment: Text.AlignVCenter
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSm
                        font.bold: true
                        color: Theme.warningText
                        text: screen.st.driftWarning || ""
                    }
                }

                // 2x2 Reason Button Grid
                Grid {
                    id: reasonGrid
                    x: 0
                    y: (screen.st.driftWarning ? (summaryCard.height + 68) : (summaryCard.height + 12))
                    columns: 2
                    spacing: 8
                    Repeater {
                        model: screen.st.reasons || []
                        Btn {
                            required property var modelData
                            width: 196
                            height: 52
                            size: Theme.fontMd
                            selected: screen.st.reason === modelData
                            text: modelData
                            onTapped: screen.app.stocktake.stocktakeReason(modelData)
                        }
                    }
                }

                // Type Reason Input Button
                Btn {
                    id: typeReasonBtn
                    x: 0
                    y: reasonGrid.y + 120
                    width: 400
                    height: 48
                    size: Theme.fontMd
                    selected: !!screen.st.reason && (screen.st.reasons || []).indexOf(screen.st.reason) < 0
                    text: (screen.st.reason && (screen.st.reasons || []).indexOf(screen.st.reason) < 0) ? ("Reason: " + screen.st.reason) : "Type reason"
                    onTapped: screen.app.stocktake.stocktakeTypeReason()
                }

                // Status / Feedback Message
                Label {
                    x: 4
                    y: typeReasonBtn.y + 54
                    width: 392
                    height: Math.max(24, 480 - (typeReasonBtn.y + 54))
                    verticalAlignment: Text.AlignVCenter
                    wrapMode: Text.WordWrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontSm
                    font.bold: true
                    color: screen.status.messageGood ? Theme.primary : Theme.danger
                    text: screen.status.message || ""
                }

                // Bottom Action Buttons (64px height)
                Btn {
                    visible: !screen.st.askingDiscard
                    x: 0
                    y: 488
                    width: 400
                    height: 64
                    primary: true
                    size: Theme.fontLg
                    text: "Commit stocktake"
                    enabled: !!screen.st.canCommit
                    reason: screen.st.commitReason || ""
                    onTapped: screen.app.stocktake.stocktakeCommit()
                }
                Btn {
                    visible: !screen.st.askingDiscard
                    x: 0
                    y: 560
                    width: 400
                    height: 64
                    size: Theme.fontLg
                    text: "Discard draft"
                    onTapped: screen.app.stocktake.stocktakeAskDiscard(true)
                }

                // Double-tap safe Discard confirmation (Keep draft takes Discard draft's exact position)
                Btn {
                    visible: !!screen.st.askingDiscard
                    x: 0
                    y: 488
                    width: 400
                    height: 64
                    danger: true
                    selected: true
                    size: Theme.fontLg
                    text: "Confirm discard draft"
                    onTapped: screen.app.stocktake.stocktakeDiscard()
                }
                Btn {
                    visible: !!screen.st.askingDiscard
                    x: 0
                    y: 560
                    width: 400
                    height: 64
                    size: Theme.fontLg
                    text: "Keep draft"
                    onTapped: screen.app.stocktake.stocktakeAskDiscard(false)
                }
            }

            // --- Keypad Count Entry Panel ---
            Rectangle {
                anchors.fill: parent
                visible: !!screen.editing.open
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle
                border.width: 1

                Label {
                    x: 16
                    y: 12
                    width: 368
                    elide: Text.ElideRight
                    font.pixelSize: Theme.fontLg
                    font.bold: true
                    text: screen.editing.name || ""
                }
                Label {
                    x: 16
                    y: 40
                    width: 368
                    font.pixelSize: Theme.fontMd
                    color: Theme.textMuted
                    text: "Expected: " + (screen.editing.expected || "0")
                }

                Rectangle {
                    x: 16
                    y: 68
                    width: 368
                    height: 48
                    radius: Theme.radiusMd
                    color: Theme.surfaceMuted
                    border.color: Theme.selected
                    border.width: 2
                    Label {
                        anchors.fill: parent
                        anchors.leftMargin: 12
                        anchors.rightMargin: 12
                        verticalAlignment: Text.AlignVCenter
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: Theme.fontHeading
                        font.bold: true
                        text: (screen.editing.entry || "0") + (screen.editing.unit ? " " + screen.editing.unit : "")
                    }
                }

                Row {
                    x: 16
                    y: 124
                    spacing: 8
                    Btn {
                        visible: !screen.editing.weighed
                        width: 84
                        height: 48
                        text: "-1"
                        onTapped: screen.app.stocktake.stocktakeStepEdit(-1)
                    }
                    Btn {
                        visible: !screen.editing.weighed
                        width: 84
                        height: 48
                        text: "+1"
                        onTapped: screen.app.stocktake.stocktakeStepEdit(1)
                    }
                    Btn {
                        width: screen.editing.weighed ? 368 : 184
                        height: 48
                        size: Theme.fontMd
                        text: "Clear count"
                        enabled: !!screen.editing.canClear
                        onTapped: screen.app.stocktake.stocktakeClearEdit()
                    }
                }

                Keypad {
                    app: screen.app
                    x: 16
                    y: 182
                    keyWidth: 117
                    keyHeight: 62
                    allowDecimal: !!screen.editing.allowDecimal
                }

                Label {
                    x: 16
                    y: 462
                    width: 368
                    height: 70
                    verticalAlignment: Text.AlignVCenter
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontSm
                    font.bold: true
                    color: screen.status.message ? (screen.status.messageGood ? Theme.primary : Theme.danger) : Theme.warningText
                    text: screen.status.message || screen.editing.rulesNote || screen.editing.driftNote || ""
                }

                Btn {
                    x: 16
                    y: 544
                    width: 136
                    height: 64
                    text: "Cancel"
                    onTapped: screen.app.stocktake.stocktakeCancelEdit()
                }
                Btn {
                    x: 160
                    y: 544
                    width: 224
                    height: 64
                    primary: true
                    text: "Save count"
                    enabled: !!screen.editing.canSave
                    reason: "Enter a count"
                    onTapped: screen.app.stocktake.stocktakeSaveEdit()
                }
            }
        }
    }

    // Scope ChoicePicker overlay (category or supplier)
    ChoicePicker {
        app: screen.app
        p: screen.pickerData
        z: 2
        visible: !!screen.pickerData.open
    }
}
