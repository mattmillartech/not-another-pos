pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: componentRoot
    required property Controller app
    property var imp: componentRoot.app.importing.view

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: componentRoot.app
        admin: true
        section: true
        title: "Import CSV"
        backText: componentRoot.imp.step === "done" ? "" : "Products"
        navEnabled: !componentRoot.imp.busy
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
                id: delegateItem
                required property var modelData
                width: 246
                height: 48
                Label {
                    width: 246
                    height: 38
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    font.bold: componentRoot.imp.step === delegateItem.modelData.key
                    color: componentRoot.imp.step === delegateItem.modelData.key ? Theme.selected : Theme.textMuted
                    text: delegateItem.modelData.label
                }
                Rectangle {
                    y: 40
                    width: 246
                    height: componentRoot.imp.step === delegateItem.modelData.key ? 4 : 1
                    color: componentRoot.imp.step === delegateItem.modelData.key ? Theme.selected : Theme.border
                }
            }
        }
    }

    // STEP 1: Choose CSV file from local or USB storage
    Item {
        visible: componentRoot.imp.step === "files"
        x: 0; y: 120; width: 1024; height: 648

        FolderList {
            x: 8
            f: componentRoot.imp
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
                selected: componentRoot.imp.mode === "upsert"
                enabled: !componentRoot.imp.busy
                text: "Update and add (upsert by key)"
                onTapped: componentRoot.app.importing.importSetMode("upsert")
            }
            Btn {
                y: 104; width: 400; height: 64
                selected: componentRoot.imp.mode === "add_only"
                enabled: !componentRoot.imp.busy
                text: "Add new only (reject existing keys)"
                onTapped: componentRoot.app.importing.importSetMode("add_only")
            }

            Label { y: 188; font.bold: true; text: "Templates & export" }
            Btn {
                y: 220; width: 400; height: 64
                enabled: !componentRoot.imp.busy
                text: "Export starter template (.csv)"
                onTapped: componentRoot.app.importing.exportTemplate()
            }
            Btn {
                y: 292; width: 400; height: 64
                enabled: !componentRoot.imp.busy
                text: "Export current catalogue (.csv)"
                onTapped: componentRoot.app.importing.exportCatalog()
            }

            Label {
                y: 372
                width: 400
                wrapMode: Text.WordWrap
                font.bold: true
                color: componentRoot.imp.error ? Theme.danger : Theme.primary
                text: componentRoot.imp.error || componentRoot.imp.notice || ""
            }
        }
    }

    // STEP 2: Auto-mapped columns with touch-friendly paged controls
    Item {
        visible: componentRoot.imp.step === "mapping"
        x: 0; y: 120; width: 1024; height: 648

        Row {
            x: 8; y: 0; spacing: 8
            Label {
                width: 380; height: 56
                verticalAlignment: Text.AlignVCenter
                wrapMode: Text.WordWrap
                font.bold: true
                text: (componentRoot.imp.fileName || "") + " (" + (componentRoot.imp.rowCount || 0) + " rows) \u00b7 " + (componentRoot.imp.presetLabel || "")
            }
            Btn { width: 112; height: 56; size: 16; selected: componentRoot.imp.preset === "native"; text: "Native"; enabled: !componentRoot.imp.busy; onTapped: componentRoot.app.importing.importSetPreset("native") }
            Btn { width: 112; height: 56; size: 16; selected: componentRoot.imp.preset === "square"; text: "Square"; enabled: !componentRoot.imp.busy; onTapped: componentRoot.app.importing.importSetPreset("square") }
            Btn { width: 112; height: 56; size: 16; selected: componentRoot.imp.preset === "shopify"; text: "Shopify"; enabled: !componentRoot.imp.busy; onTapped: componentRoot.app.importing.importSetPreset("shopify") }
            Btn {
                width: 260; height: 56; size: 16
                selected: componentRoot.imp.mode === "add_only"
                enabled: !componentRoot.imp.busy
                text: componentRoot.imp.mode === "upsert" ? "Mode: Update & add" : "Mode: Add new only"
                onTapped: componentRoot.app.importing.importSetMode(componentRoot.imp.mode === "upsert" ? "add_only" : "upsert")
            }
        }

        Label { x: 8; y: 64; width: 252; font.bold: true; color: Theme.textSecondary; text: "Product field" }
        Label { x: 268; y: 64; width: 400; font.bold: true; color: Theme.textSecondary; text: "CSV column (< and > to change)" }
        Label { x: 680; y: 64; width: 336; font.bold: true; color: Theme.textSecondary; text: "Sample value" }

        Column {
            x: 8; y: 96; spacing: 8
            Repeater {
                model: componentRoot.imp.mapRows || []
                Item {
                    id: delegateItem2
                    required property var modelData
                    width: 1008; height: 64
                    Label {
                        width: 252; height: 64
                        verticalAlignment: Text.AlignVCenter
                        font.bold: true
                        text: delegateItem2.modelData.label
                    }
                    Btn { x: 260; width: 64; height: 64; size: 24; enabled: !componentRoot.imp.busy; text: "<"; onTapped: componentRoot.app.importing.importCycleColumnBack(delegateItem2.modelData.field) }
                    Btn { x: 596; width: 64; height: 64; size: 24; enabled: !componentRoot.imp.busy; text: ">"; onTapped: componentRoot.app.importing.importCycleColumn(delegateItem2.modelData.field) }
                    Btn {
                        x: 332; width: 256; height: 64
                        selected: delegateItem2.modelData.column !== "(unmapped)"
                        enabled: !componentRoot.imp.busy
                        text: delegateItem2.modelData.column
                        onTapped: componentRoot.app.importing.importCycleColumn(delegateItem2.modelData.field)
                    }
                    Label {
                        x: 672; width: 336; height: 64
                        verticalAlignment: Text.AlignVCenter
                        color: Theme.textSecondary
                        text: delegateItem2.modelData.sample
                    }
                }
            }
        }

        Label {
            x: 8; y: 540; width: 1008
            color: Theme.danger
            font.bold: true
            text: componentRoot.imp.error || componentRoot.imp.missingRequiredText || componentRoot.imp.notice || ""
        }

        Row {
            x: 8; y: 576; spacing: 8
            Btn { width: 140; height: 64; text: "Previous step"; enabled: !componentRoot.imp.busy; onTapped: componentRoot.app.importing.importBack() }
            Pager {
                page: componentRoot.imp.mapPage || 0
                pages: componentRoot.imp.mapPages || 1
                buttonWidth: 140
                labelWidth: 160
                barHeight: 64
                controlsEnabled: !componentRoot.imp.busy
                onTurned: function(delta) { componentRoot.app.importing.importTurn(delta) }
            }
            Btn { width: 396; height: 64; primary: true; text: "Preview import"; enabled: !!componentRoot.imp.canPreview; onTapped: componentRoot.app.importing.importRunPreview() }
        }
    }

    // STEP 3: Dry-run preview and atomic commit
    Item {
        visible: componentRoot.imp.step === "preview"
        x: 0; y: 120; width: 1024; height: 648

        Row {
            x: 8; y: 0; spacing: 8
            Label {
                width: 520; height: 56
                verticalAlignment: Text.AlignVCenter
                font.bold: true
                text: "New: " + (componentRoot.imp.newCount || 0) + "   Update: " + (componentRoot.imp.updateCount || 0) + "   Same: " + (componentRoot.imp.unchangedCount || 0) + "   Errors: " + (componentRoot.imp.errorCount || 0)
            }
            Btn { width: 120; height: 56; size: 16; selected: componentRoot.imp.filterMode === "all"; text: "All"; enabled: !componentRoot.imp.busy; onTapped: componentRoot.app.importing.importSetFilter("all") }
            Btn { width: 160; height: 56; size: 16; selected: componentRoot.imp.filterMode === "changes"; text: "Changes"; enabled: !componentRoot.imp.busy; onTapped: componentRoot.app.importing.importSetFilter("changes") }
            Btn {
                width: 184; height: 56; size: 16
                selected: componentRoot.imp.filterMode === "errors"
                danger: (componentRoot.imp.errorCount || 0) > 0
                text: "Errors (" + (componentRoot.imp.errorCount || 0) + ")"
                enabled: !componentRoot.imp.busy
                onTapped: componentRoot.app.importing.importSetFilter("errors")
            }
        }

        Column {
            x: 8; y: 68; spacing: 8
            Repeater {
                model: componentRoot.imp.previewRows || []
                Rectangle {
                    id: delegateItem3
                    required property var modelData
                    width: 1008
                    height: 72
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: modelData.action === "error" ? Theme.danger : Theme.borderSubtle
                    border.width: modelData.action === "error" ? 2 : 1

                    Rectangle {
                        x: 10; y: 16; width: 92; height: 40; radius: Theme.radiusSm
                        color: delegateItem3.modelData.action === "add" ? Theme.primary : delegateItem3.modelData.action === "update" ? Theme.selected : delegateItem3.modelData.action === "error" ? Theme.danger : Theme.textSubtle
                        Label {
                            anchors.centerIn: parent
                            font.pixelSize: Theme.fontBodySm
                            font.bold: true
                            color: Theme.textOnDark
                            text: delegateItem3.modelData.badge
                        }
                    }
                    Label {
                        x: 114; y: 8; width: 760
                        font.pixelSize: Theme.fontBody
                        font.bold: true
                        text: delegateItem3.modelData.title
                    }
                    Label {
                        x: 880; y: 8; width: 116
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: Theme.fontBody
                        font.bold: true
                        text: delegateItem3.modelData.price
                    }
                    Label {
                        x: 114; y: 38; width: 882
                        font.pixelSize: Theme.fontMd
                        color: delegateItem3.modelData.action === "error" ? Theme.danger : Theme.textSecondary
                        text: delegateItem3.modelData.detail
                    }
                }
            }
        }

        Label {
            visible: !!componentRoot.imp.hasPreview && (componentRoot.imp.previewRows || []).length === 0
            x: 8; y: 120; width: 1008
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            font.pixelSize: Theme.fontBody
            color: Theme.textMuted
            text: componentRoot.imp.filterMode === "errors"
                ? "No errors found in this CSV."
                : componentRoot.imp.filterMode === "changes"
                    ? "No additions or updates in this view."
                    : "No rows to preview."
        }

        Label {
            x: 8; y: 544; width: 1008; height: 26
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontMd
            font.bold: true
            color: (componentRoot.imp.error || ((componentRoot.imp.errorCount || 0) > 0 && !componentRoot.imp.notice)) ? Theme.danger : Theme.primary
            text: componentRoot.imp.error || componentRoot.imp.notice || (!componentRoot.imp.hasPreview ? "Reload the file to review changes." :
                (componentRoot.imp.errorCount || 0) > 0
                    ? ("Commit blocked: fix " + componentRoot.imp.errorCount + " error(s) in the CSV, or export the error report.")
                    : (!componentRoot.imp.canCommit ? "Nothing to import: all rows match the current catalogue." : "Ready to import."
                        + (componentRoot.imp.stockCount ? " " + componentRoot.imp.stockCount + " stock count(s) will be corrected." : "")
                        + (componentRoot.imp.skippedCount ? " " + componentRoot.imp.skippedCount + " picture-only row(s) left out." : ""))
            )
        }

        Row {
            x: 8; y: 576; spacing: 8
            Btn { width: 116; height: 64; text: "Previous step"; enabled: !componentRoot.imp.busy; onTapped: componentRoot.app.importing.importBack() }
            Pager {
                page: componentRoot.imp.previewPage || 0
                pages: componentRoot.imp.previewPages || 1
                buttonWidth: 96
                labelWidth: 104
                barHeight: 64
                controlsEnabled: !componentRoot.imp.busy
                pageText: ((componentRoot.imp.previewPage || 0) + 1) + " / " + (componentRoot.imp.previewPages || 1)
                onTurned: function(delta) { componentRoot.app.importing.importTurn(delta) }
            }
            Btn {
                width: 132; height: 64
                enabled: !componentRoot.imp.busy
                text: "Reload CSV"
                onTapped: componentRoot.app.importing.importReloadFile()
            }
            Btn {
                width: 164; height: 64
                danger: (componentRoot.imp.errorCount || 0) > 0
                enabled: (componentRoot.imp.errorCount || 0) > 0 && !componentRoot.imp.busy
                text: "Export errors"
                onTapped: componentRoot.app.importing.importExportErrors()
            }
            Btn {
                width: 252; height: 64
                primary: true
                enabled: !!componentRoot.imp.canCommit
                text: "Commit import"
                onTapped: componentRoot.app.importing.importCommit()
            }
        }
    }

    // STEP 4: Done
    Item {
        visible: componentRoot.imp.step === "done"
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
                    text: "Added: " + (componentRoot.imp.doneAdded || 0) + "    Updated: " + (componentRoot.imp.doneUpdated || 0) + "    Unchanged: " + (componentRoot.imp.doneUnchanged || 0)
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
                    text: componentRoot.imp.doneNotice || ""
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
        visible: !!componentRoot.imp.busy
        text: componentRoot.imp.busyText || "Working..."
    }
}
