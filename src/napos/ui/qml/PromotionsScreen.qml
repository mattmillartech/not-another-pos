pragma ComponentBehavior: Bound
import QtQuick

// Admin > Settings > Promotions: paged automatic promotion rules on the left, touch editor on the right.
Item {
    id: screen
    required property Controller app
    property var s: screen.app.status
    property var p: screen.app.promotions.view
    readonly property string backTarget: topBar.backText

    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Promotions"
        backText: "Settings"
        onBack: screen.app.go("settings")
    }

    // Left Column: Paged automatic promotions list
    Label {
        x: 16; y: 68; width: 488
        font.pixelSize: Theme.fontTitle; font.bold: true
        color: Theme.textPrimary
        text: "Automatic promotions"
    }
    Label {
        x: 16; y: 96; width: 488
        font.pixelSize: Theme.fontSm
        color: Theme.textMuted
        text: "Best matching deal applies automatically at checkout"
    }
    Column {
        x: 8; y: 124; spacing: 8
        Repeater {
            model: screen.p.rows || []
            ListRow {
                id: promoCard
                required property var modelData
                width: 496; height: 112
                selected: !!promoCard.modelData.selected
                onTapped: screen.app.promotions.promoPick(promoCard.modelData.id)
                Label {
                    x: 14; y: 14; width: 392
                    font.pixelSize: Theme.fontLg; font.bold: true
                    color: promoCard.modelData.active ? Theme.textPrimary : Theme.textMuted
                    elide: Text.ElideRight
                    text: promoCard.modelData.name
                }
                Label {
                    x: 14; y: 44; width: 392
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    wrapMode: Text.WordWrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    text: promoCard.modelData.summary
                }
                Label {
                    anchors.right: parent.right; anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    font.pixelSize: Theme.fontMd; font.bold: true
                    color: promoCard.modelData.active ? Theme.successText : Theme.textMuted
                    text: promoCard.modelData.status
                }
            }
        }
    }
    Label {
        x: 16; y: 144; width: 480
        visible: (screen.p.rows || []).length === 0
        wrapMode: Text.WordWrap
        color: Theme.textMuted
        text: "No automatic promotions yet. Tap + New promotion to add one."
    }
    Label {
        x: 16; y: 616; width: 480; height: 68
        verticalAlignment: Text.AlignBottom
        wrapMode: Text.WordWrap
        font.bold: true
        color: screen.s.messageGood ? Theme.successText : Theme.danger
        text: screen.s.message || ""
    }
    Row {
        x: 8; y: 696; spacing: 8
        Btn {
            width: 112; height: 64; size: Theme.fontMd
            text: "Previous"
            enabled: (screen.p.page || 0) > 0
            onTapped: screen.app.promotions.promoTurn(-1)
        }
        Btn {
            width: 96; height: 64; size: Theme.fontMd
            text: "Next"
            enabled: (screen.p.page || 0) + 1 < (screen.p.pages || 1)
            onTapped: screen.app.promotions.promoTurn(1)
        }
        Btn {
            objectName: "newPromotionBtn"
            width: 272; height: 64; size: Theme.fontBody
            primary: true
            text: "+ New promotion"
            onTapped: screen.app.promotions.promoNew()
        }
    }

    // Right Column: Edit Promotion Card
    Rectangle {
        x: 516; y: 68; width: 500; height: 692
        radius: Theme.radiusMd
        color: Theme.surface
        border.color: Theme.borderSubtle

        Label {
            anchors.centerIn: parent
            width: 440
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            color: Theme.textMuted
            visible: !screen.p.hasEditor
            text: "Select a promotion on the left, or tap + New promotion."
        }

        // Main Editor
        Item {
            anchors.fill: parent
            anchors.margins: 16
            visible: !!screen.p.hasEditor && !screen.p.subpanel

            Row {
                x: 0; y: 0; spacing: 8
                Btn {
                    objectName: "promoNameBtn"
                    width: 344; height: 48; size: Theme.fontBody
                    text: screen.p.editTitle || ""
                    onTapped: screen.app.promotions.promoEditName()
                }
                Btn {
                    objectName: "promoActiveBtn"
                    width: 116; height: 48; size: Theme.fontMd
                    selected: !!screen.p.active
                    text: screen.p.active ? "Active" : "Paused"
                    onTapped: screen.app.promotions.promoToggleActive()
                }
            }

            Label {
                x: 0; y: 58
                font.pixelSize: Theme.fontSm; color: Theme.textMuted
                text: "Rule type"
            }
            Row {
                x: 0; y: 78; spacing: 6
                Btn {
                    width: 112; height: 48; size: 14
                    selected: screen.p.ruleType === "percent"
                    text: "Percent off"
                    onTapped: screen.app.promotions.promoRuleType("percent")
                }
                Btn {
                    width: 112; height: 48; size: 14
                    selected: screen.p.ruleType === "amount"
                    text: "Amount off"
                    onTapped: screen.app.promotions.promoRuleType("amount")
                }
                Btn {
                    width: 112; height: 48; size: 14
                    selected: screen.p.ruleType === "threshold"
                    text: "Threshold"
                    onTapped: screen.app.promotions.promoRuleType("threshold")
                }
                Btn {
                    width: 114; height: 48; size: 14
                    selected: screen.p.ruleType === "bxgy"
                    text: "Buy X Get Y"
                    onTapped: screen.app.promotions.promoRuleType("bxgy")
                }
            }

            // Parameters for percent / amount
            Item {
                x: 0; y: 138; width: 468; height: 132
                visible: screen.p.ruleType === "percent" || screen.p.ruleType === "amount"
                Label { x: 0; y: 0; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: "Discount value" }
                Label { x: 238; y: 0; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: "Applies to" }
                Btn {
                    objectName: "promoDiscountValueBtn"
                    x: 0; y: 20; width: 230; height: 50; size: Theme.fontBody
                    text: screen.p.discountDisplay || ""
                    onTapped: screen.app.promotions.promoOpenKeypad("discount")
                }
                Btn {
                    objectName: "promoTargetBtn"
                    x: 238; y: 20; width: 230; height: 50; size: 15
                    text: screen.p.targetDisplay || ""
                    onTapped: screen.app.promotions.promoOpenPicker("target")
                }
                Btn {
                    x: 0; y: 78; width: 230; height: 48; size: 15
                    text: "Min spend: " + (screen.p.minSpendDisplay || "None")
                    onTapped: screen.app.promotions.promoOpenKeypad("min_spend")
                }
                Btn {
                    x: 238; y: 78; width: 230; height: 48; size: 15
                    text: "Min qty: " + (screen.p.minQtyDisplay || "None")
                    onTapped: screen.app.promotions.promoOpenKeypad("min_qty")
                }
            }

            // Parameters for threshold
            Item {
                x: 0; y: 138; width: 468; height: 132
                visible: screen.p.ruleType === "threshold"
                Label { x: 0; y: 0; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: "Discount & target" }
                Btn {
                    x: 0; y: 20; width: 148; height: 50; size: 15
                    text: screen.p.discountDisplay || ""
                    onTapped: screen.app.promotions.promoOpenKeypad("discount")
                }
                Btn {
                    x: 156; y: 20; width: 74; height: 50; size: 15
                    selected: screen.p.discountMode === "percent"
                    text: screen.p.discountMode === "percent" ? "% off" : "$ off"
                    onTapped: screen.app.promotions.promoToggleDiscountMode()
                }
                Btn {
                    x: 238; y: 20; width: 230; height: 50; size: 15
                    text: screen.p.targetDisplay || ""
                    onTapped: screen.app.promotions.promoOpenPicker("target")
                }
                Btn {
                    x: 0; y: 78; width: 230; height: 48; size: 15
                    text: "Min spend: " + (screen.p.minSpendDisplay || "None")
                    onTapped: screen.app.promotions.promoOpenKeypad("min_spend")
                }
                Btn {
                    x: 238; y: 78; width: 230; height: 48; size: 15
                    text: "Min qty: " + (screen.p.minQtyDisplay || "None")
                    onTapped: screen.app.promotions.promoOpenKeypad("min_qty")
                }
            }

            // Parameters for Buy X Get Y
            Item {
                x: 0; y: 138; width: 468; height: 132
                visible: screen.p.ruleType === "bxgy"
                Label { x: 0; y: 0; font.pixelSize: Theme.fontSm; color: Theme.textMuted; text: "Bundle quantities & targets" }
                Btn {
                    x: 0; y: 20; width: 112; height: 50; size: 15
                    text: "Buy: " + (screen.p.buyQtyDisplay || "2")
                    onTapped: screen.app.promotions.promoOpenKeypad("buy_qty")
                }
                Btn {
                    x: 120; y: 20; width: 348; height: 50; size: 15
                    text: "Buy: " + (screen.p.targetDisplay || "")
                    onTapped: screen.app.promotions.promoOpenPicker("target")
                }
                Btn {
                    x: 0; y: 78; width: 112; height: 48; size: 15
                    text: "Get: " + (screen.p.getQtyDisplay || "1")
                    onTapped: screen.app.promotions.promoOpenKeypad("get_qty")
                }
                Btn {
                    x: 120; y: 78; width: 176; height: 48; size: 14
                    text: screen.p.rewardDisplay || ""
                    onTapped: screen.app.promotions.promoOpenPicker("reward")
                }
                Btn {
                    x: 304; y: 78; width: 100; height: 48; size: 15
                    text: screen.p.discountDisplay || ""
                    onTapped: screen.app.promotions.promoOpenKeypad("discount")
                }
                Btn {
                    x: 412; y: 78; width: 56; height: 48; size: 15
                    selected: screen.p.discountMode === "percent"
                    text: screen.p.discountMode === "percent" ? "%" : "$"
                    onTapped: screen.app.promotions.promoToggleDiscountMode()
                }
            }

            // Schedule (local till time)
            Label {
                x: 0; y: 280
                font.pixelSize: Theme.fontSm; color: Theme.textMuted
                text: "Schedule (local till time)"
            }
            Row {
                x: 0; y: 302; spacing: 6
                Repeater {
                    model: screen.p.days || []
                    Btn {
                        id: dayBtn
                        required property var modelData
                        width: 61; height: 48; size: 14
                        selected: !!dayBtn.modelData.on
                        text: dayBtn.modelData.label
                        onTapped: screen.app.promotions.promoToggleDay(dayBtn.modelData.day)
                    }
                }
            }
            Row {
                x: 0; y: 358; spacing: 8
                Btn {
                    width: 230; height: 48; size: Theme.fontMd
                    text: screen.p.startTimeDisplay || "Start: Any"
                    onTapped: screen.app.promotions.promoOpenKeypad("start_time")
                }
                Btn {
                    width: 230; height: 48; size: Theme.fontMd
                    text: screen.p.endTimeDisplay || "End: Any"
                    onTapped: screen.app.promotions.promoOpenKeypad("end_time")
                }
            }
            Row {
                x: 0; y: 414; spacing: 8
                Label {
                    width: 244; height: 48
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Theme.fontBodySm
                    color: Theme.textMuted
                    elide: Text.ElideRight
                    text: screen.p.datesDisplay || "Dates: Always active"
                }
                Btn {
                    width: 106; height: 48; size: 14
                    text: "Start date"
                    onTapped: screen.app.promotions.promoEditDate("start")
                }
                Btn {
                    width: 102; height: 48; size: 14
                    text: "End date"
                    onTapped: screen.app.promotions.promoEditDate("end")
                }
            }

            // Checkout preview box
            Rectangle {
                x: 0; y: 476; width: 468; height: 54
                radius: Theme.radiusMd
                color: Theme.successSurface
                border.color: Theme.successBorder
                Label {
                    anchors.fill: parent
                    anchors.leftMargin: 12; anchors.rightMargin: 12
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Theme.fontBodySm; font.bold: true
                    color: Theme.successText
                    elide: Text.ElideRight
                    text: screen.p.previewLabel || ""
                }
            }

            Rectangle { x: 0; y: 544; width: 468; height: 1; color: Theme.divider }

            // Bottom Action Row
            Btn {
                objectName: "promoDeleteBtn"
                x: 0; y: 560; width: 112; height: 64; size: Theme.fontMd
                danger: true
                visible: !!screen.p.canDelete
                text: "Delete"
                onTapped: screen.app.promotions.promoDelete()
            }
            Btn {
                x: 164; y: 560; width: 112; height: 64; size: Theme.fontMd
                text: "Cancel"
                onTapped: screen.app.promotions.promoCancel()
            }
            Btn {
                objectName: "promoSaveBtn"
                x: 284; y: 560; width: 184; height: 64; size: Theme.fontBody
                primary: true
                text: "Save promotion"
                onTapped: screen.app.promotions.promoSave()
            }
        }

        // Numeric Keypad Subpanel
        Item {
            anchors.fill: parent
            anchors.margins: 16
            visible: screen.p.subpanel === "keypad"
            Label {
                x: 0; y: 0; width: 468
                font.pixelSize: Theme.fontHeading; font.bold: true
                text: screen.p.keypadTitle || ""
            }
            Label {
                x: 0; y: 40; width: 468
                font.pixelSize: Theme.fontDisplayMd; font.bold: true
                text: screen.p.entry || "0"
            }
            Keypad {
                app: screen.app
                x: 0; y: 108
                keyHeight: 64
                allowDecimal: !!screen.p.keypadDecimal
            }
            Row {
                x: 0; y: 560; spacing: 8
                Btn {
                    width: 112; height: 64; size: Theme.fontMd
                    text: "Cancel"
                    onTapped: screen.app.promotions.promoCloseSubpanel()
                }
                Btn {
                    width: 112; height: 64; size: Theme.fontMd
                    visible: !!screen.p.keypadClearable
                    text: "Clear"
                    onTapped: screen.app.promotions.promoClearKeypad()
                }
                Btn {
                    width: screen.p.keypadClearable ? 228 : 348; height: 64; size: Theme.fontBody
                    primary: true
                    text: "Apply"
                    enabled: (screen.p.entry || "") !== ""
                    onTapped: screen.app.promotions.promoApplyKeypad()
                }
            }
        }

        // Scope Picker Subpanel (target or reward)
        Item {
            anchors.fill: parent
            anchors.margins: 16
            visible: screen.p.subpanel === "target" || screen.p.subpanel === "reward"
            Row {
                x: 0; y: 0; spacing: 8
                Label {
                    width: 344; height: 48
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Theme.fontHeading; font.bold: true
                    text: screen.p.subpanel === "reward" ? "Choose reward target" : "Applies to"
                }
                Btn {
                    width: 116; height: 48; size: Theme.fontMd
                    text: "Cancel"
                    onTapped: screen.app.promotions.promoCloseSubpanel()
                }
            }
            Row {
                x: 0; y: 60; spacing: 8
                Btn {
                    width: 150; height: 48; size: 15
                    text: "All items"
                    onTapped: screen.app.promotions.promoChooseScope("all", "")
                }
                Btn {
                    width: 150; height: 48; size: 15
                    selected: screen.p.pickerTab === "category"
                    text: "Categories"
                    onTapped: screen.app.promotions.promoPickerTab("category")
                }
                Btn {
                    width: 152; height: 48; size: 15
                    selected: screen.p.pickerTab === "product"
                    text: "Products"
                    onTapped: screen.app.promotions.promoPickerTab("product")
                }
            }
            Column {
                x: 0; y: 120; spacing: 8
                Repeater {
                    model: screen.p.pickerRows || []
                    Btn {
                        id: pickItem
                        required property var modelData
                        width: 468; height: 56; size: Theme.fontMd
                        text: pickItem.modelData.label
                        onTapped: screen.app.promotions.promoChooseScope(pickItem.modelData.kind, pickItem.modelData.value)
                    }
                }
            }
            Pager {
                x: 0; y: 560; buttonWidth: 148; labelWidth: 156; barHeight: 64
                page: screen.p.pickerPage || 0
                pages: screen.p.pickerPages || 1
                onTurned: function(delta) { screen.app.promotions.promoTurnPicker(delta) }
            }
        }
    }
}
