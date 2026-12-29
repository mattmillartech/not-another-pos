import QtQuick

Item {
    id: componentRoot
    required property var app
    property var imp: componentRoot.app.importing.view

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: componentRoot.app
        admin: true
        section: true
        title: "Import CSV"
        backText: imp.step === "done" ? "" : "Products"
        navEnabled: !imp.busy
        onBack: componentRoot.app.go("admin")
    }

    // Step indicator bar
    Row {
        x: 8
        y: 64
        spacing: 8
        Repeater {
            model: [
                { key: "files", label: "1. Choose file" },
                { key: "mapping", label: "2. Map columns" },
                { key: "preview", label: "3. Preview & commit" },
                { key: "done", label: "4. Done" }
            ]
            // Plain text over a line: nothing here can be tapped, so nothing looks like a button.
            Item {
                width: 246
                height: 48
                Label {
                    width: 246
                    height: 38
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    font.bold: imp.step === modelData.key
                    color: imp.step === modelData.key ? Theme.selected : Theme.textMuted
                    text: modelData.label
                }
                Rectangle {
                    y: 40
                    width: 246
                    height: imp.step === modelData.key ? 4 : 1
                    color: imp.step === modelData.key ? Theme.selected : Theme.border
                }
            }
        }
    }

    // STEP 1: Choose CSV file from local or USB storage
    Item {
        visible: imp.step === "files"
        x: 0; y: 120; width: 1024; height: 648

        FolderList {
            x: 8
            f: imp
            showRefresh: true
            empty: "No CSV files or folders here. Tap Export starter template to create a sample file, or choose another folder."
            onUp: componentRoot.app.importing.importUp()
            onRefresh: componentRoot.app.importing.importRefresh()
            onPicked: function(path) { componentRoot.app.importing.importSelectFile(path) }
            onRoot: function(path) { componentRoot.app.importing.importBrowse(path) }
            onTurned: function(delta) { componentRoot.app.importing.importTurn(delta) }
        }

        Item {
            x: 616; y: 0; width: 400; height: 640
            Label { font.bold: true; text: "Import mode" }
            Btn {
                y: 32; width: 400; height: 64
                selected: imp.mode === "upsert"
                enabled: !imp.busy
                text: "Update and add (upsert by key)"
                onTapped: componentRoot.app.importing.importSetMode("upsert")
            }
            Btn {
                y: 104; width: 400; height: 64
                selected: imp.mode === "add_only"
                enabled: !imp.busy
                text: "Add new only (reject existing keys)"
                onTapped: componentRoot.app.importing.importSetMode("add_only")
            }

            Label { y: 188; font.bold: true; text: "Templates & export" }
            Btn {
                y: 220; width: 400; height: 64
                enabled: !imp.busy
                text: "Export starter template (.csv)"
                onTapped: componentRoot.app.importing.exportTemplate()
            }
            Btn {
                y: 292; width: 400; height: 64
                enabled: !imp.busy
                text: "Export current catalogue (.csv)"
                onTapped: componentRoot.app.importing.exportCatalog()
            }

            Label {
                y: 372
                width: 400
                wrapMode: Text.WordWrap
                font.bold: true
                color: imp.error ? Theme.danger : Theme.primary
                text: imp.error || imp.notice || ""
            }
        }
    }

    // STEP 2: Auto-mapped columns with touch-friendly paged controls
    Item {
        visible: imp.step === "mapping"
        x: 0; y: 120; width: 1024; height: 648

        Row {
            x: 8; y: 0; spacing: 8
            Label {
                width: 380; height: 56
                verticalAlignment: Text.AlignVCenter
                wrapMode: Text.WordWrap
                font.bold: true
                text: (imp.fileName || "") + " (" + (imp.rowCount || 0) + " rows) \u00b7 " + (imp.presetLabel || "")
            }
            Btn { width: 112; height: 56; size: 16; selected: imp.preset === "native"; text: "Native"; enabled: !imp.busy; onTapped: componentRoot.app.importing.importSetPreset("native") }
            Btn { width: 112; height: 56; size: 16; selected: imp.preset === "square"; text: "Square"; enabled: !imp.busy; onTapped: componentRoot.app.importing.importSetPreset("square") }
            Btn { width: 112; height: 56; size: 16; selected: imp.preset === "shopify"; text: "Shopify"; enabled: !imp.busy; onTapped: componentRoot.app.importing.importSetPreset("shopify") }
            Btn {
                width: 260; height: 56; size: 16
                selected: imp.mode === "add_only"
                enabled: !imp.busy
                text: imp.mode === "upsert" ? "Mode: Update & add" : "Mode: Add new only"
                onTapped: componentRoot.app.importing.importSetMode(imp.mode === "upsert" ? "add_only" : "upsert")
            }
        }

        Label { x: 8; y: 64; width: 252; font.bold: true; color: Theme.textSecondary; text: "Product field" }
        Label { x: 268; y: 64; width: 400; font.bold: true; color: Theme.textSecondary; text: "CSV column (< and > to change)" }
        Label { x: 680; y: 64; width: 336; font.bold: true; color: Theme.textSecondary; text: "Sample value" }

        Column {
            x: 8; y: 96; spacing: 8
            Repeater {
                model: imp.mapRows || []
                Item {
                    width: 1008; height: 64
                    Label {
                        width: 252; height: 64
                        verticalAlignment: Text.AlignVCenter
                        font.bold: true
                        text: modelData.label
                    }
                    Btn { x: 260; width: 64; height: 64; size: 24; enabled: !imp.busy; text: "<"; onTapped: componentRoot.app.importing.importCycleColumnBack(modelData.field) }
                    Btn { x: 596; width: 64; height: 64; size: 24; enabled: !imp.busy; text: ">"; onTapped: componentRoot.app.importing.importCycleColumn(modelData.field) }
                    Btn {
                        x: 332; width: 256; height: 64
                        selected: modelData.column !== "(unmapped)"
                        enabled: !imp.busy
                        text: modelData.column
                        onTapped: componentRoot.app.importing.importCycleColumn(modelData.field)
                    }
                    Label {
                        x: 672; width: 336; height: 64
                        verticalAlignment: Text.AlignVCenter
                        color: Theme.textSecondary
                        text: modelData.sample
                    }
                }
            }
        }

        Label {
            x: 8; y: 540; width: 1008
            color: Theme.danger
            font.bold: true
            text: imp.error || imp.missingRequiredText || imp.notice || ""
        }

        Row {
            x: 8; y: 576; spacing: 8
            Btn { width: 140; height: 64; text: "Previous step"; enabled: !imp.busy; onTapped: componentRoot.app.importing.importBack() }
            Pager {
                page: imp.mapPage || 0
                pages: imp.mapPages || 1
                buttonWidth: 140
                labelWidth: 160
                barHeight: 64
                controlsEnabled: !imp.busy
                onTurned: function(delta) { componentRoot.app.importing.importTurn(delta) }
            }
            Btn { width: 396; height: 64; primary: true; text: "Preview import"; enabled: !!imp.canPreview; onTapped: componentRoot.app.importing.importRunPreview() }
        }
    }

    // STEP 3: Dry-run preview and atomic commit
    Item {
        visible: imp.step === "preview"
        x: 0; y: 120; width: 1024; height: 648

        Row {
            x: 8; y: 0; spacing: 8
            Label {
                width: 520; height: 56
                verticalAlignment: Text.AlignVCenter
                font.bold: true
                text: "New: " + (imp.newCount || 0) + "   Update: " + (imp.updateCount || 0) + "   Same: " + (imp.unchangedCount || 0) + "   Errors: " + (imp.errorCount || 0)
            }
            Btn { width: 120; height: 56; size: 16; selected: imp.filterMode === "all"; text: "All"; enabled: !imp.busy; onTapped: componentRoot.app.importing.importSetFilter("all") }
            Btn { width: 160; height: 56; size: 16; selected: imp.filterMode === "changes"; text: "Changes"; enabled: !imp.busy; onTapped: componentRoot.app.importing.importSetFilter("changes") }
            Btn {
                width: 184; height: 56; size: 16
                selected: imp.filterMode === "errors"
                danger: (imp.errorCount || 0) > 0
                text: "Errors (" + (imp.errorCount || 0) + ")"
                enabled: !imp.busy
                onTapped: componentRoot.app.importing.importSetFilter("errors")
            }
        }

        Column {
            x: 8; y: 68; spacing: 8
            Repeater {
                model: imp.previewRows || []
                Rectangle {
                    width: 1008
                    height: 72
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: modelData.action === "error" ? Theme.danger : Theme.borderSubtle
                    border.width: modelData.action === "error" ? 2 : 1

                    Rectangle {
                        x: 10; y: 16; width: 92; height: 40; radius: Theme.radiusSm
                        color: modelData.action === "add" ? Theme.primary : modelData.action === "update" ? Theme.selected : modelData.action === "error" ? Theme.danger : Theme.textSubtle
                        Label {
                            anchors.centerIn: parent
                            font.pixelSize: Theme.fontBodySm
                            font.bold: true
                            color: Theme.textOnDark
                            text: modelData.badge
                        }
                    }
                    Label {
                        x: 114; y: 8; width: 760
                        font.pixelSize: Theme.fontBody
                        font.bold: true
                        text: modelData.title
                    }
                    Label {
                        x: 880; y: 8; width: 116
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: Theme.fontBody
                        font.bold: true
                        text: modelData.price
                    }
                    Label {
                        x: 114; y: 38; width: 882
                        font.pixelSize: Theme.fontMd
                        color: modelData.action === "error" ? Theme.danger : Theme.textSecondary
                        text: modelData.detail
                    }
                }
            }
        }

        Label {
            visible: !!imp.hasPreview && (imp.previewRows || []).length === 0
            x: 8; y: 120; width: 1008
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontBody
            color: Theme.textMuted
            text: imp.filterMode === "errors"
                ? "No errors found in this CSV."
                : imp.filterMode === "changes"
                    ? "No additions or updates in this view."
                    : "No rows to preview."
        }

        Label {
            x: 8; y: 544; width: 1008; height: 26
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontMd
            font.bold: true
            color: (imp.error || ((imp.errorCount || 0) > 0 && !imp.notice)) ? Theme.danger : Theme.primary
            text: imp.error || imp.notice || (!imp.hasPreview ? "Reload the file to review changes." :
                (imp.errorCount || 0) > 0
                    ? ("Commit blocked: fix " + imp.errorCount + " error(s) in the CSV, or export the error report.")
                    : (!imp.canCommit ? "Nothing to import: all rows match the current catalogue." : "Ready to import."
                        + (imp.stockCount ? " " + imp.stockCount + " stock count(s) will be corrected." : "")
                        + (imp.skippedCount ? " " + imp.skippedCount + " picture-only row(s) left out." : ""))
            )
        }

        Row {
            x: 8; y: 576; spacing: 8
            Btn { width: 116; height: 64; text: "Previous step"; enabled: !imp.busy; onTapped: componentRoot.app.importing.importBack() }
            Pager {
                page: imp.previewPage || 0
                pages: imp.previewPages || 1
                buttonWidth: 96
                labelWidth: 104
                barHeight: 64
                controlsEnabled: !imp.busy
                pageText: ((imp.previewPage || 0) + 1) + " / " + (imp.previewPages || 1)
                onTurned: function(delta) { componentRoot.app.importing.importTurn(delta) }
            }
            Btn {
                width: 132; height: 64
                enabled: !imp.busy
                text: "Reload CSV"
                onTapped: componentRoot.app.importing.importReloadFile()
            }
            Btn {
                width: 164; height: 64
                danger: (imp.errorCount || 0) > 0
                enabled: (imp.errorCount || 0) > 0 && !imp.busy
                text: "Export errors"
                onTapped: componentRoot.app.importing.importExportErrors()
            }
            Btn {
                width: 252; height: 64
                primary: true
                enabled: !!imp.canCommit
                text: "Commit import"
                onTapped: componentRoot.app.importing.importCommit()
            }
        }
    }

    // STEP 4: Done
    Item {
        visible: imp.step === "done"
        x: 0; y: 120; width: 1024; height: 648

        Rectangle {
            x: 162; y: 64; width: 700; height: 340; radius: Theme.radiusLg
            color: Theme.surface
            border.color: Theme.borderSubtle
            Column {
                anchors.fill: parent
                anchors.margins: 32
                spacing: 18
                Label { font.pixelSize: Theme.fontH1; font.bold: true; color: Theme.primary; text: "Catalogue import complete" }
                Label {
                    font.pixelSize: Theme.fontHeading
                    text: "Added: " + (imp.doneAdded || 0) + "    Updated: " + (imp.doneUpdated || 0) + "    Unchanged: " + (imp.doneUnchanged || 0)
                }
                Label {
                    width: 636
                    wrapMode: Text.WordWrap
                    color: Theme.textSecondary
                    text: "Past sales and tax settings were not changed. Each changed stock count was recorded as a correction."
                }
                Label {
                    objectName: "importNotice"
                    width: 636
                    visible: text !== ""
                    wrapMode: Text.WordWrap
                    font.bold: true
                    color: Theme.danger
                    text: imp.doneNotice || ""
                }
            }
        }

        Row {
            x: 162; y: 448; spacing: 16
            Btn { width: 342; height: 64; text: "Import another file"; onTapped: componentRoot.app.importing.importBack() }
            Btn { width: 342; height: 64; primary: true; text: "Back to products"; onTapped: componentRoot.app.go("admin") }
        }
    }

    // Busy overlay while off-UI-thread work runs
    BusyOverlay {
        visible: !!imp.busy
        text: imp.busyText || "Working..."
    }
}
