import QtQuick

Item {
    property var v: app.view
    property var imp: v.importing

    Header { title: "ADMIN  \u00b7  Import CSV"; admin: true }
    Btn { x: 824; y: 4; width: 192; height: 48; text: "Back to products"; enabled: !imp.busy; onTapped: app.go("admin") }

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
                    color: imp.step === modelData.key ? "#1f3b57" : "#4a545e"
                    text: modelData.label
                }
                Rectangle {
                    y: 40
                    width: 246
                    height: imp.step === modelData.key ? 4 : 1
                    color: imp.step === modelData.key ? "#1f3b57" : "#8b949e"
                }
            }
        }
    }

    // STEP 1: Choose CSV file from local or USB storage
    Item {
        visible: imp.step === "files"
        x: 0; y: 120; width: 1024; height: 648

        Item {
            x: 8; y: 0; width: 600; height: 640
            Row {
                spacing: 8
                Btn { width: 88; height: 48; text: "Up"; enabled: imp.canUp && !imp.busy; onTapped: app.importUp() }
                Repeater {
                    model: imp.roots || []
                    Btn {
                        width: 162
                        height: 48
                        size: 16
                        selected: imp.folder === modelData.path
                        text: modelData.label
                        enabled: !imp.busy
                        onTapped: app.importBrowse(modelData.path)
                    }
                }
            }
            Label {
                y: 56
                width: 600
                height: 32
                verticalAlignment: Text.AlignVCenter
                font.pixelSize: 16
                color: "#374151"
                elide: Text.ElideLeft
                text: "Folder: " + (imp.folder || "")
            }
            Column {
                y: 96
                spacing: 8
                Repeater {
                    model: imp.entries || []
                    Btn {
                        width: 600
                        height: 64
                        size: 18
                        text: modelData.isDir ? ("[Folder]  " + modelData.name) : modelData.name
                        enabled: !imp.busy
                        onTapped: app.importSelectFile(modelData.path)
                    }
                }
            }
            Label {
                visible: (imp.entries || []).length === 0
                y: 120
                width: 600
                wrapMode: Text.WordWrap
                color: "#4a5568"
                text: "No CSV files or folders here. Tap Export starter template to create a sample file, or choose another folder."
            }
            Row {
                y: 576
                spacing: 8
                Btn { width: 160; height: 64; text: "Previous"; enabled: imp.filePage > 0 && !imp.busy; onTapped: app.importTurn(-1) }
                Label {
                    width: 264; height: 64
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    text: "Page " + ((imp.filePage || 0) + 1) + " of " + (imp.filePages || 1)
                }
                Btn { width: 160; height: 64; text: "Next"; enabled: (imp.filePage || 0) + 1 < (imp.filePages || 1) && !imp.busy; onTapped: app.importTurn(1) }
            }
        }

        Item {
            x: 616; y: 0; width: 400; height: 640
            Label { font.bold: true; text: "Import mode" }
            Btn {
                y: 32; width: 400; height: 64
                selected: imp.mode === "upsert"
                enabled: !imp.busy
                text: "Update and add (upsert by key)"
                onTapped: app.importSetMode("upsert")
            }
            Btn {
                y: 104; width: 400; height: 64
                selected: imp.mode === "add_only"
                enabled: !imp.busy
                text: "Add new only (reject existing keys)"
                onTapped: app.importSetMode("add_only")
            }

            Label { y: 188; font.bold: true; text: "Templates & export" }
            Btn {
                y: 220; width: 400; height: 64
                enabled: !imp.busy
                text: "Export starter template (.csv)"
                onTapped: app.exportTemplate()
            }
            Btn {
                y: 292; width: 400; height: 64
                enabled: !imp.busy
                text: "Export current catalogue (.csv)"
                onTapped: app.exportCatalog()
            }

            Label {
                y: 372
                width: 400
                wrapMode: Text.WordWrap
                font.bold: true
                color: imp.error ? "#a3261b" : "#14633f"
                text: imp.error || imp.notice || ""
            }

            Btn {
                y: 576; width: 400; height: 64
                enabled: !imp.busy
                text: "Back to products"
                onTapped: app.go("admin")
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
            Btn { width: 112; height: 56; size: 16; selected: imp.preset === "native"; text: "Native"; enabled: !imp.busy; onTapped: app.importSetPreset("native") }
            Btn { width: 112; height: 56; size: 16; selected: imp.preset === "square"; text: "Square"; enabled: !imp.busy; onTapped: app.importSetPreset("square") }
            Btn { width: 112; height: 56; size: 16; selected: imp.preset === "shopify"; text: "Shopify"; enabled: !imp.busy; onTapped: app.importSetPreset("shopify") }
            Btn {
                width: 260; height: 56; size: 16
                selected: imp.mode === "add_only"
                enabled: !imp.busy
                text: imp.mode === "upsert" ? "Mode: Update & add" : "Mode: Add new only"
                onTapped: app.importSetMode(imp.mode === "upsert" ? "add_only" : "upsert")
            }
        }

        Label { x: 8; y: 64; width: 252; font.bold: true; color: "#374151"; text: "Product field" }
        Label { x: 268; y: 64; width: 400; font.bold: true; color: "#374151"; text: "CSV column (< and > to change)" }
        Label { x: 680; y: 64; width: 336; font.bold: true; color: "#374151"; text: "First row sample" }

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
                    Btn { x: 260; width: 64; height: 64; size: 24; enabled: !imp.busy; text: "<"; onTapped: app.importCycleColumnBack(modelData.field) }
                    Btn { x: 596; width: 64; height: 64; size: 24; enabled: !imp.busy; text: ">"; onTapped: app.importCycleColumn(modelData.field) }
                    Btn {
                        x: 332; width: 256; height: 64
                        selected: modelData.column !== "(unmapped)"
                        enabled: !imp.busy
                        text: modelData.column
                        onTapped: app.importCycleColumn(modelData.field)
                    }
                    Label {
                        x: 672; width: 336; height: 64
                        verticalAlignment: Text.AlignVCenter
                        color: "#374151"
                        text: modelData.sample
                    }
                }
            }
        }

        Label {
            x: 8; y: 540; width: 1008
            color: "#a3261b"
            font.bold: true
            text: imp.error || ""
        }

        Row {
            x: 8; y: 576; spacing: 8
            Btn { width: 140; height: 64; text: "Back"; enabled: !imp.busy; onTapped: app.importBack() }
            Btn { width: 140; height: 64; text: "Previous"; enabled: (imp.mapPage || 0) > 0 && !imp.busy; onTapped: app.importTurn(-1) }
            Label {
                width: 160; height: 64
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                text: "Page " + ((imp.mapPage || 0) + 1) + " of " + (imp.mapPages || 1)
            }
            Btn { width: 140; height: 64; text: "Next"; enabled: (imp.mapPage || 0) + 1 < (imp.mapPages || 1) && !imp.busy; onTapped: app.importTurn(1) }
            Btn { width: 396; height: 64; primary: true; text: "Preview import"; enabled: !imp.busy; onTapped: app.importRunPreview() }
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
            Btn { width: 120; height: 56; size: 16; selected: imp.filterMode === "all"; text: "All"; enabled: !imp.busy; onTapped: app.importSetFilter("all") }
            Btn { width: 160; height: 56; size: 16; selected: imp.filterMode === "changes"; text: "Changes"; enabled: !imp.busy; onTapped: app.importSetFilter("changes") }
            Btn {
                width: 184; height: 56; size: 16
                selected: imp.filterMode === "errors"
                danger: (imp.errorCount || 0) > 0
                text: "Errors (" + (imp.errorCount || 0) + ")"
                enabled: !imp.busy
                onTapped: app.importSetFilter("errors")
            }
        }

        Column {
            x: 8; y: 68; spacing: 8
            Repeater {
                model: imp.previewRows || []
                Rectangle {
                    width: 1008
                    height: 72
                    radius: 8
                    color: "#ffffff"
                    border.color: modelData.action === "error" ? "#a3261b" : "#cfd6dd"
                    border.width: modelData.action === "error" ? 2 : 1

                    Rectangle {
                        x: 10; y: 16; width: 92; height: 40; radius: 6
                        color: modelData.action === "add" ? "#14633f" : modelData.action === "update" ? "#1f3b57" : modelData.action === "error" ? "#a3261b" : "#6b7280"
                        Label {
                            anchors.centerIn: parent
                            font.pixelSize: 15
                            font.bold: true
                            color: "#ffffff"
                            text: modelData.badge
                        }
                    }
                    Label {
                        x: 114; y: 8; width: 760
                        font.pixelSize: 18
                        font.bold: true
                        text: modelData.title
                    }
                    Label {
                        x: 880; y: 8; width: 116
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: 18
                        font.bold: true
                        text: modelData.price
                    }
                    Label {
                        x: 114; y: 38; width: 882
                        font.pixelSize: 16
                        color: modelData.action === "error" ? "#a3261b" : "#374151"
                        text: modelData.detail
                    }
                }
            }
        }

        Label {
            x: 8; y: 544; width: 1008; height: 26
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: 17
            font.bold: true
            color: (imp.error || ((imp.errorCount || 0) > 0 && !imp.notice)) ? "#a3261b" : "#14633f"
            text: imp.error || imp.notice || (
                (imp.errorCount || 0) > 0
                    ? ("Commit blocked: fix " + imp.errorCount + " error(s) in the CSV, or export the error report.")
                    : (!imp.canCommit ? "Nothing to import: all rows match the current catalogue." : "Ready to import."
                        + (imp.stockCount ? " " + imp.stockCount + " stock count(s) will be corrected." : "")
                        + (imp.skippedCount ? " " + imp.skippedCount + " picture-only row(s) left out." : ""))
            )
        }

        Row {
            x: 8; y: 576; spacing: 8
            Btn { width: 120; height: 64; text: "Back"; enabled: !imp.busy; onTapped: app.importBack() }
            Btn { width: 120; height: 64; text: "Previous"; enabled: (imp.previewPage || 0) > 0 && !imp.busy; onTapped: app.importTurn(-1) }
            Label {
                width: 116; height: 64
                horizontalAlignment: Text.AlignHCenter
                verticalAlignment: Text.AlignVCenter
                text: ((imp.previewPage || 0) + 1) + " / " + (imp.previewPages || 1)
            }
            Btn { width: 120; height: 64; text: "Next"; enabled: (imp.previewPage || 0) + 1 < (imp.previewPages || 1) && !imp.busy; onTapped: app.importTurn(1) }
            Btn {
                width: 196; height: 64
                danger: (imp.errorCount || 0) > 0
                enabled: (imp.errorCount || 0) > 0 && !imp.busy
                text: "Export errors"
                onTapped: app.importExportErrors()
            }
            Btn {
                width: 296; height: 64
                primary: true
                enabled: imp.canCommit
                text: "Commit import"
                onTapped: app.importCommit()
            }
        }
    }

    // STEP 4: Done
    Item {
        visible: imp.step === "done"
        x: 0; y: 120; width: 1024; height: 648

        Rectangle {
            x: 162; y: 64; width: 700; height: 340; radius: 12
            color: "#ffffff"
            border.color: "#cfd6dd"
            Column {
                anchors.fill: parent
                anchors.margins: 32
                spacing: 18
                Label { font.pixelSize: 32; font.bold: true; color: "#14633f"; text: "Catalogue import complete" }
                Label {
                    font.pixelSize: 24
                    text: "Added: " + (imp.doneAdded || 0) + "    Updated: " + (imp.doneUpdated || 0) + "    Unchanged: " + (imp.doneUnchanged || 0)
                }
                Label {
                    width: 636
                    wrapMode: Text.WordWrap
                    color: "#374151"
                    text: "Past sales and tax settings were not changed. Each changed stock count was recorded as a correction."
                }
            }
        }

        Row {
            x: 162; y: 448; spacing: 16
            Btn { width: 342; height: 64; text: "Import another file"; onTapped: app.importBack() }
            Btn { width: 342; height: 64; primary: true; text: "Back to products"; onTapped: app.go("admin") }
        }
    }

    // Busy overlay while off-UI-thread work runs
    Rectangle {
        anchors.fill: parent
        visible: imp.busy
        color: "#66000000"
        MouseArea { anchors.fill: parent }
        Rectangle {
            anchors.centerIn: parent
            width: 420; height: 120; radius: 12
            color: "#ffffff"
            border.color: "#1f3b57"
            border.width: 2
            Label {
                anchors.centerIn: parent
                font.pixelSize: 22
                font.bold: true
                text: imp.busyText || "Working..."
            }
        }
    }
}
