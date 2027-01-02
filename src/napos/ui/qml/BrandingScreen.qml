pragma ComponentBehavior: Bound
import QtQuick

// Theme preset selector with live preview, explicit save/reset, and optional local merchant logo.
Item {
    id: screen
    required property Controller app
    readonly property var v: screen.app.view
    readonly property var b: screen.v.branding || ({})
    readonly property var picker: screen.b.picker || ({})
    readonly property string backTarget: screen.b.pickerOpen ? "Branding" : topBar.backText

    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Theme & branding"
        backText: screen.b.pickerOpen ? "Branding" : "Shop & branding"
        onBack: {
            if (screen.b.pickerOpen)
                screen.app.closeLogoPicker()
            else
                screen.app.go("shop")
        }
    }

    // Left pane: curated theme presets with live preview, save, cancel, and reset to default.
    Column {
        x: 20
        y: 74
        width: 500
        spacing: 10
        visible: !screen.b.pickerOpen

        Label {
            width: 500
            font.pixelSize: Theme.fontMd
            font.bold: true
            color: Theme.textSecondary
            text: screen.b.previewing
                ? "Theme palette (previewing " + (screen.b.activeThemeName || "") + ")"
                : "Theme palette (saved: " + (screen.b.savedThemeName || "Classic NAPOS") + ")"
        }

        Repeater {
            model: screen.b.presets || []
            FocusableCard {
                id: presetCard
                required property var modelData
                width: 500
                height: 98
                radius: Theme.radiusLg
                baseColor: presetCard.modelData.active ? Theme.surfaceSelected : Theme.surface
                pressedColor: presetCard.modelData.active ? Theme.surfaceSelectedPressed : Theme.surfacePressed
                borderColor: presetCard.modelData.active ? Theme.selected : Theme.border
                border.width: presetCard.modelData.active ? 2 : 1
                checkable: true
                checked: !!presetCard.modelData.active
                accessibleName: (presetCard.modelData.name || "Theme")
                    + (presetCard.modelData.active && !presetCard.modelData.saved
                        ? ", Preview"
                        : (presetCard.modelData.saved ? ", Saved" : ""))
                accessibleDescription: presetCard.modelData.description || ""
                onTapped: screen.app.previewTheme(presetCard.modelData.key)

                Row {
                    id: swatchRow
                    x: 16
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 6
                    Repeater {
                        model: presetCard.modelData.swatches || []
                        Rectangle {
                            required property var modelData
                            width: 24
                            height: 44
                            radius: Theme.radiusSm
                            color: modelData
                            border.width: 1
                            border.color: Theme.border
                        }
                    }
                }

                Column {
                    x: 146
                    width: 240
                    anchors.verticalCenter: parent.verticalCenter
                    spacing: 4
                    Label {
                        width: parent.width
                        font.pixelSize: Theme.fontBody
                        font.bold: true
                        elide: Text.ElideRight
                        color: Theme.textPrimary
                        text: presetCard.modelData.name || ""
                    }
                    Label {
                        width: parent.width
                        font.pixelSize: Theme.fontSm
                        wrapMode: Text.WordWrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                        color: Theme.textMuted
                        text: presetCard.modelData.description || ""
                    }
                }

                Rectangle {
                    visible: !!(presetCard.modelData.active || presetCard.modelData.saved)
                    anchors.right: parent.right
                    anchors.rightMargin: 14
                    anchors.verticalCenter: parent.verticalCenter
                    height: 30
                    width: badgeLabel.implicitWidth + 18
                    radius: 15
                    color: presetCard.modelData.active ? Theme.selected : Theme.surfaceMuted
                    border.width: presetCard.modelData.active ? 0 : 1
                    border.color: Theme.border
                    Label {
                        id: badgeLabel
                        anchors.centerIn: parent
                        font.pixelSize: Theme.fontXs
                        font.bold: true
                        color: presetCard.modelData.active ? Theme.textOnDark : Theme.textSecondary
                        text: presetCard.modelData.active && !presetCard.modelData.saved
                            ? "Preview"
                            : (presetCard.modelData.saved ? "Saved" : "")
                    }
                }
            }
        }

        Item { width: 1; height: 4 }

        Row {
            spacing: 10
            Btn {
                width: 186
                height: 64
                primary: true
                enabled: !!screen.b.previewing
                reason: "Choose a different theme"
                text: "Save theme"
                onTapped: screen.app.saveTheme()
            }
            Btn {
                width: 126
                height: 64
                enabled: !!screen.b.previewing
                text: "Cancel"
                onTapped: screen.app.cancelThemePreview()
            }
            Btn {
                width: 168
                height: 64
                size: Theme.fontMd
                enabled: !screen.b.isDefault
                text: "Reset default"
                onTapped: screen.app.resetTheme()
            }
        }
    }

    // Right pane: optional local merchant logo, clerk header toggle/preview, and monochrome receipt preview.
    Column {
        x: 544
        y: 74
        width: 460
        spacing: 8
        visible: !screen.b.pickerOpen

        Label {
            width: 460
            font.pixelSize: Theme.fontMd
            font.bold: true
            color: Theme.textSecondary
            text: "Merchant logo (optional, stored locally)"
        }

        Rectangle {
            width: 460
            height: 108
            radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.border
            clip: true

            Image {
                objectName: "brandingLogoPreview"
                visible: !!screen.b.hasLogo
                anchors.fill: parent
                anchors.margins: 10
                fillMode: Image.PreserveAspectFit
                smooth: true
                source: screen.b.logoSource || ""
            }

            Column {
                visible: !screen.b.hasLogo
                anchors.centerIn: parent
                width: 420
                spacing: 4
                Label {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    font.pixelSize: Theme.fontBody
                    font.bold: true
                    color: Theme.textMuted
                    text: "No logo configured"
                }
                Label {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontSm
                    color: Theme.textSubtle
                    text: "Optional PNG, JPEG or WebP from Pictures or USB."
                }
            }
        }

        Row {
            spacing: 10
            Btn {
                width: 240
                height: 52
                size: Theme.fontMd
                text: screen.b.hasLogo ? "Replace logo" : "Choose logo"
                onTapped: screen.app.openLogoPicker()
            }
            Btn {
                width: 210
                height: 52
                size: Theme.fontMd
                danger: true
                enabled: !!screen.b.hasLogo
                text: "Remove logo"
                onTapped: screen.app.removeLogo()
            }
        }

        Btn {
            objectName: "brandingHeaderLogoToggle"
            width: 460
            height: 52
            size: Theme.fontMd
            checkable: true
            selected: !!screen.b.headerLogo
            enabled: !!screen.b.hasLogo
            reason: "Add a logo first"
            text: screen.b.headerLogo ? "Show logo in clerk header: on" : "Show logo in clerk header: off"
            onTapped: screen.app.toggleHeaderLogo()
        }

        Rectangle {
            objectName: "brandingClerkHeaderPreview"
            width: 460
            height: 52
            radius: Theme.radiusMd
            color: Theme.selected
            border.width: 1
            border.color: Theme.selectedEdge
            clip: true

            Row {
                visible: !!screen.b.hasLogo && !!screen.b.headerLogo && previewHeaderLogoImg.status === Image.Ready
                x: 10
                width: 292
                height: 40
                anchors.verticalCenter: parent.verticalCenter
                spacing: 8
                Rectangle {
                    id: previewLogoFrame
                    readonly property real naturalWidth: previewHeaderLogoImg.implicitHeight > 0
                        ? Math.round(32 * previewHeaderLogoImg.implicitWidth / previewHeaderLogoImg.implicitHeight) + 8
                        : 64
                    width: Math.max(40, Math.min(92, naturalWidth))
                    height: 40
                    radius: Theme.radiusSm
                    color: Theme.surface
                    border.width: 1
                    border.color: Theme.borderSubtle
                    clip: true
                    anchors.verticalCenter: parent.verticalCenter
                    Image {
                        id: previewHeaderLogoImg
                        objectName: "brandingClerkHeaderLogoPreview"
                        anchors.fill: parent
                        anchors.margins: 4
                        fillMode: Image.PreserveAspectFit
                        smooth: true
                        source: screen.b.logoSource || ""
                    }
                }
                Label {
                    width: Math.max(0, 292 - previewLogoFrame.width - 8)
                    anchors.verticalCenter: parent.verticalCenter
                    color: Theme.textOnDark
                    font.pixelSize: Theme.fontMd
                    font.bold: true
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: Theme.fontSm
                    text: screen.b.clerkName || "Alex"
                }
            }

            Label {
                visible: !(!!screen.b.hasLogo && !!screen.b.headerLogo && previewHeaderLogoImg.status === Image.Ready)
                x: 12
                width: 290
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.textOnDark
                font.pixelSize: Theme.fontMd
                font.bold: true
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: Theme.fontSm
                text: (screen.b.headerShopName || screen.b.shopName || "Not Another POS") + "  \u00b7  " + (screen.b.clerkName || "Alex")
            }

            Label {
                anchors.right: parent.right
                anchors.rightMargin: 12
                anchors.verticalCenter: parent.verticalCenter
                color: Theme.bannerHighlight
                font.pixelSize: Theme.fontXs
                font.bold: true
                text: "Clerk header preview"
            }
        }

        Btn {
            width: 460
            height: 52
            size: Theme.fontMd
            checkable: true
            selected: !!screen.b.receiptLogo
            enabled: !!screen.b.hasLogo
            reason: "Add a logo first"
            text: screen.b.receiptLogo ? "Include logo on receipt header: on" : "Include logo on receipt header: off"
            onTapped: screen.app.toggleReceiptLogo()
        }

        Label {
            width: 460
            font.pixelSize: Theme.fontSm
            color: Theme.textMuted
            text: "Thermal receipt header preview (" + (screen.b.receiptColumns === 32 ? "58 mm" : "80 mm") + " monochrome)"
        }

        Rectangle {
            width: 460
            height: 168
            radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.border
            clip: true

            Column {
                anchors.centerIn: parent
                width: 420
                spacing: 6

                Image {
                    objectName: "brandingReceiptLogoPreview"
                    visible: !!screen.b.hasLogo && !!screen.b.receiptLogo
                    width: Math.min(parent.width, 280)
                    height: visible ? 72 : 0
                    anchors.horizontalCenter: parent.horizontalCenter
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                    source: screen.b.receiptLogoSource || ""
                }

                Text {
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    font.family: Theme.receiptFamily
                    font.pixelSize: 13
                    lineHeight: 1.35
                    color: Theme.textPrimary
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    text: screen.b.headerPreview || ""
                }

                Label {
                    visible: !screen.b.receiptLogo
                    width: parent.width
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontXs
                    color: Theme.textSubtle
                    text: screen.b.hasLogo
                        ? "Receipt header logo is off (text-only default; opt in for ESC/POS raster printers)."
                        : "Text-only receipt header (default)."
                }
            }
        }
    }

    // Touch-friendly logo picker overlay (Pictures and removable USB drives).
    Item {
        x: 0
        y: 56
        width: 1024
        height: 712
        visible: !!screen.b.pickerOpen

        Rectangle { anchors.fill: parent; color: Theme.canvasBg }
        MouseArea { anchors.fill: parent }

        Label {
            x: 16
            y: 16
            width: 990
            text: "Choose a merchant logo"
            elide: Text.ElideRight
            font.pixelSize: Theme.fontHeading
        }

        Grid {
            x: 16
            y: 64
            columns: 4
            spacing: 8
            Repeater {
                model: screen.b.pickerOpen ? (screen.picker.choices || []) : []
                FocusableCard {
                    id: logoTile
                    required property var modelData
                    width: 242
                    height: 166
                    radius: Theme.radiusMd
                    accessibleName: logoTile.modelData.name || "Logo"
                    onTapped: screen.app.chooseLogo(logoTile.modelData.index)
                    Image {
                        x: 8
                        y: 8
                        width: 226
                        height: 120
                        source: logoTile.modelData.source
                        fillMode: Image.PreserveAspectFit
                    }
                    Text {
                        x: 8
                        y: 134
                        width: 226
                        textFormat: Text.PlainText
                        font.pixelSize: Theme.fontMd
                        color: Theme.textPrimary
                        elide: Text.ElideRight
                        horizontalAlignment: Text.AlignHCenter
                        text: logoTile.modelData.name
                    }
                }
            }
        }

        Label {
            x: 16
            y: 80
            width: 992
            visible: (screen.picker.choices || []).length === 0
            text: screen.picker.busy
                ? "Looking for logo images\u2026"
                : screen.picker.error || "No supported images found. Check Pictures or connect a USB drive."
        }

        Pager {
            x: 16
            y: 618
            barHeight: 64
            page: screen.picker.page !== undefined ? screen.picker.page : 0
            pages: screen.picker.pages !== undefined ? screen.picker.pages : 1
            onTurned: function(delta) { screen.app.turnLogos(delta) }
        }

        Btn {
            x: 824
            y: 618
            width: 184
            height: 64
            enabled: !screen.picker.busy
            text: "Look again"
            onTapped: screen.app.lookForLogos()
        }
    }

    Label {
        x: 20
        y: 720
        width: 984
        wrapMode: Text.WordWrap
        color: screen.v.messageGood ? Theme.primary : Theme.danger
        font.bold: true
        text: screen.v.message
    }
}
