pragma ComponentBehavior: Bound
import QtQuick

// Admin > Settings > Config export & import: portable profile settings without transaction data.
Item {
    id: screen
    required property Controller app
    readonly property var v: screen.app.view
    readonly property var c: screen.v.config || ({})
    readonly property string mode: screen.c.mode || "home"
    readonly property var summary: screen.c.summary || ({})
    readonly property var preview: screen.c.preview || ({})
    readonly property string backTarget: topBar.backText

    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Config export & import"
        backText: screen.mode === "home" ? "Settings" : "Config"
        onBack: screen.mode === "home" ? screen.app.go("settings") : screen.app.config.cancelFlow()
    }

    // ----- Home mode: overview + export/import entry buttons -----
    Item {
        x: 16
        y: 72
        width: 992
        height: 636
        visible: screen.mode === "home"

        Column {
            x: 0
            y: 0
            width: 540
            spacing: 14

            Label {
                width: 540
                font.pixelSize: Theme.fontHeading
                font.bold: true
                text: "Portable merchant configuration (v" + (screen.c.schemaVersion || 1) + ")"
            }
            Label {
                width: 540
                wrapMode: Text.WordWrap
                color: Theme.textSecondary
                text: "Move themes, merchant logo, receipt text, preferences, and nonsecret settings from a trial profile into a clean production till without restoring trial sales, stock movements, audit logs, staff passcodes, or keys."
            }
            Row {
                spacing: 12
                Btn {
                    width: 264
                    height: 72
                    primary: true
                    text: "Export configuration"
                    enabled: !screen.c.busy
                    onTapped: screen.app.config.startExport()
                }
                Btn {
                    width: 264
                    height: 72
                    text: "Import configuration"
                    enabled: !screen.c.busy
                    onTapped: screen.app.config.startImport()
                }
            }
            Label {
                width: 540
                wrapMode: Text.WordWrap
                color: Theme.textMuted
                font.pixelSize: Theme.fontMd
                text: "Catalogue products, prices, and existing tax rates are never overwritten by config import. Hardware bindings (printer, cash drawer, scale port) are surfaced for review and must be rebound in Devices.\n\nFor full disaster recovery including sales and stock, use Settings > Backups and --restore instead."
            }
            Label {
                visible: !!(screen.c.lastExportPath)
                width: 540
                wrapMode: Text.WrapAnywhere
                maximumLineCount: 2
                elide: Text.ElideRight
                color: Theme.textSecondary
                font.pixelSize: Theme.fontSm
                text: "Last export: " + (screen.c.lastExportPath || "")
            }
        }

        Rectangle {
            x: 564
            y: 0
            width: 428
            height: 396
            radius: Theme.radiusLg
            color: Theme.surface
            border.width: 1
            border.color: Theme.border

            Column {
                x: 20
                y: 18
                width: 388
                spacing: 10

                Label {
                    width: 388
                    font.pixelSize: Theme.fontTitle
                    font.bold: true
                    text: "Current profile summary"
                }
                Rectangle { width: 388; height: 1; color: Theme.divider }
                Label { width: 388; elide: Text.ElideRight; text: "Shop: " + (screen.summary.shopName || "") }
                Label { width: 388; elide: Text.ElideRight; text: "Theme: " + (screen.summary.themeName || "") }
                Label { width: 388; elide: Text.ElideRight; text: "Logo: " + (screen.summary.logoStatus || "") }
                Label { width: 388; elide: Text.ElideRight; text: "Paper width: " + (screen.summary.paperWidth || "") }
                Label { width: 388; elide: Text.ElideRight; text: "Cash rounding: " + (screen.summary.cashStep || "") }
                Label { width: 388; elide: Text.ElideRight; text: "Sales tax: " + (screen.summary.taxStatus || "") }
                Rectangle { width: 388; height: 1; color: Theme.divider }
                Label {
                    width: 388
                    wrapMode: Text.WordWrap
                    font.pixelSize: Theme.fontSm
                    color: Theme.textMuted
                    text: "Excluded: sales, receipts, stock, audit history, live drawer counts, staff passcodes, discount codes, keys, certificates, and backup paths."
                }
            }
        }
    }

    // ----- Export folder chooser & Import file chooser -----
    FolderList {
        x: 16
        y: 64
        visible: screen.mode === "export" || screen.mode === "import_pick"
        f: screen.c.files || ({})
        showRefresh: true
        empty: screen.mode === "export" ? "No subfolders here." : "No folders or .json configuration bundles here."
        onUp: screen.app.config.up()
        onRefresh: screen.app.config.refreshChooser()
        onRoot: path => screen.app.config.browse(path)
        onPicked: path => screen.app.config.browse(path)
        onTurned: delta => screen.app.config.folderTurn(delta)
    }

    Column {
        x: 640
        y: 64
        spacing: 14
        visible: screen.mode === "export"

        Label {
            width: 360
            wrapMode: Text.WordWrap
            font.bold: true
            text: "Choose a destination folder (for example, a USB stick) to save the portable configuration bundle."
        }
        Label {
            width: 360
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontMd
            color: Theme.textMuted
            text: "No sales, stock, passcodes, keys, or secrets are written to this file."
        }
        Btn { width: 360; height: 64; text: "Cancel"; onTapped: screen.app.config.cancelFlow() }
        Btn { width: 360; height: 64; text: "Look again"; enabled: !screen.c.busy; onTapped: screen.app.config.refreshChooser() }
        Btn {
            width: 360
            height: 72
            primary: true
            text: screen.c.busy ? "Exporting..." : "Export here"
            enabled: !screen.c.busy
            onTapped: screen.app.config.exportHere()
        }
        Label {
            width: 360
            wrapMode: Text.Wrap
            maximumLineCount: 6
            elide: Text.ElideRight
            color: Theme.danger
            font.bold: true
            text: (screen.c.files || ({})).error || ""
        }
    }

    Column {
        x: 640
        y: 64
        spacing: 14
        visible: screen.mode === "import_pick"

        Label {
            width: 360
            wrapMode: Text.WordWrap
            font.bold: true
            text: "Select a .napos-config.json bundle to validate and preview before applying."
        }
        Label {
            width: 360
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontMd
            color: Theme.textMuted
            text: "Nothing on this till is changed until you review the preview and tap Apply configuration."
        }
        Btn { width: 360; height: 64; text: "Cancel"; onTapped: screen.app.config.cancelFlow() }
        Btn { width: 360; height: 64; text: "Look again"; enabled: !screen.c.busy; onTapped: screen.app.config.refreshChooser() }
        Label {
            width: 360
            wrapMode: Text.Wrap
            maximumLineCount: 8
            elide: Text.ElideRight
            color: Theme.danger
            font.bold: true
            text: (screen.c.files || ({})).error || ""
        }
    }

    // ----- Import preview & explicit confirmation -----
    Item {
        x: 16
        y: 68
        width: 992
        height: 644
        visible: screen.mode === "preview"

        Label {
            x: 0
            y: 0
            width: 992
            font.pixelSize: Theme.fontTitle
            font.bold: true
            elide: Text.ElideRight
            text: "Preview: " + (screen.preview.fileName || "") + " (schema v" + (screen.preview.schemaVersion || 1) + ")"
        }
        Label {
            x: 0
            y: 30
            width: 992
            font.pixelSize: Theme.fontMd
            color: Theme.textSecondary
            text: (screen.preview.changesCount || 0) + " to update  |  "
                + (screen.preview.preservedCount || 0) + " preserved  |  "
                + (screen.preview.hardwareCount || 0) + " hardware to review  |  "
                + (screen.preview.unchangedCount || 0) + " unchanged"
        }

        Column {
            x: 0
            y: 64
            width: 992
            spacing: 8

            Repeater {
                model: screen.preview.rows || []
                Rectangle {
                    id: diffRow
                    required property var modelData
                    width: 992
                    height: 80
                    radius: Theme.radiusMd
                    color: diffRow.modelData.status === "hardware_review"
                        ? Theme.warningSurface
                        : diffRow.modelData.status === "preserved"
                            ? Theme.surfaceMuted
                            : Theme.surface
                    border.width: 1
                    border.color: diffRow.modelData.status === "hardware_review"
                        ? Theme.warningBorder
                        : Theme.border

                    Column {
                        x: 14
                        y: 8
                        width: 770
                        spacing: 3

                        Label {
                            width: 770
                            font.pixelSize: Theme.fontMd
                            font.bold: true
                            elide: Text.ElideRight
                            text: (diffRow.modelData.section || "") + " — " + (diffRow.modelData.label || "")
                        }
                        Label {
                            width: 770
                            font.pixelSize: Theme.fontSm
                            color: Theme.textSecondary
                            elide: Text.ElideRight
                            text: "Current: " + (diffRow.modelData.current || "") + "   ->   Bundle: " + (diffRow.modelData.incoming || "")
                        }
                        Label {
                            visible: !!(diffRow.modelData.note)
                            width: 770
                            font.pixelSize: Theme.fontSm
                            color: diffRow.modelData.status === "hardware_review" ? Theme.warningText : Theme.textMuted
                            elide: Text.ElideRight
                            text: diffRow.modelData.note || ""
                        }
                    }

                    Rectangle {
                        anchors.right: parent.right
                        anchors.rightMargin: 14
                        anchors.verticalCenter: parent.verticalCenter
                        width: 180
                        height: 32
                        radius: 16
                        color: diffRow.modelData.status === "hardware_review"
                            ? Theme.warningBanner
                            : diffRow.modelData.status === "preserved"
                                ? Theme.surfaceDisabled
                                : Theme.surfaceSelected
                        border.width: 1
                        border.color: diffRow.modelData.status === "hardware_review"
                            ? Theme.warningBorder
                            : Theme.border

                        Label {
                            anchors.centerIn: parent
                            font.pixelSize: Theme.fontSm
                            font.bold: true
                            color: diffRow.modelData.status === "hardware_review"
                                ? Theme.warningText
                                : Theme.textPrimary
                            text: diffRow.modelData.status === "hardware_review"
                                ? "Review in Devices"
                                : diffRow.modelData.status === "preserved"
                                    ? "Preserved (target)"
                                    : "Will update"
                        }
                    }
                }
            }

            Label {
                visible: (screen.preview.rows || []).length === 0
                width: 992
                color: Theme.textMuted
                text: "All supported settings in this bundle already match this till."
            }
        }

        Label {
            visible: (screen.preview.blockingErrors || []).length > 0
            x: 0
            y: 504
            width: 992
            color: Theme.danger
            font.bold: true
            elide: Text.ElideRight
            text: (screen.preview.blockingErrors || []).join(" ")
        }

        Pager {
            x: 0
            y: 564
            page: screen.preview.page || 0
            pages: screen.preview.pages || 1
            buttonWidth: 140
            labelWidth: 180
            barHeight: 72
            controlsEnabled: !screen.c.busy
            onTurned: delta => screen.app.config.previewTurn(delta)
        }

        Row {
            x: 508
            y: 564
            spacing: 12
            Btn {
                width: 200
                height: 72
                text: "Cancel"
                onTapped: screen.app.config.cancelFlow()
            }
            Btn {
                width: 272
                height: 72
                primary: true
                text: screen.c.busy ? "Applying..." : "Apply configuration"
                enabled: !!screen.preview.canApply
                reason: (screen.preview.blockingErrors || []).length > 0 ? "Resolve blocking error first" : ""
                onTapped: screen.app.config.applyImport()
            }
        }
    }

    Label {
        x: 16
        y: 724
        width: 992
        elide: Text.ElideRight
        color: screen.v.messageGood ? Theme.primary : Theme.danger
        font.bold: true
        visible: screen.mode === "home" || screen.mode === "preview"
        text: screen.v.message || ""
    }
}
