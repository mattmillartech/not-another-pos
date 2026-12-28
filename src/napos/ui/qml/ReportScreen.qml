import QtQuick

Item {
    required property var app
    Component { id: reportSetupComponent; ReportSetup { app: screen.app } }
    Component { id: reportTableComponent; ReportTable { app: screen.app } }
    Component { id: reportClosesComponent; ReportCloses { app: screen.app } }
    id: screen
    property var v: screen.app.view
    property var r: v.reports || ({})
    property string mode: r.mode || ""
    Header { app: screen.app; title: "ADMIN  \u00b7  Reports"; admin: true; adminNav: true; navEnabled: !(screen.r.files && screen.r.files.busy) }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: screen.mode === "setup" || screen.mode === "closes"
        Repeater {
            model: [["sales", "Sales"], ["vouchers", "Voucher claim"], ["payouts", "Payouts"], ["closes", "Day closes"], ["close", "Close day"]]
            Btn {
                width: 195
                selected: screen.r.report === modelData[0]
                text: modelData[1]
                onTapped: modelData[0] === "close" ? screen.app.go("close") : screen.app.reportTab(modelData[0])
            }
        }
    }
    Loader {
        anchors.fill: parent
        sourceComponent: screen.mode === "setup" ? reportSetupComponent : screen.mode === "table" ? reportTableComponent : screen.mode === "closes" ? reportClosesComponent : null
    }

    // ----- where to save it -----
    ExportFolderPanel {
        visible: screen.mode === "files"
        files: screen.r.files || ({})
        fileName: screen.r.fileName || ""
        heading: "Where should the report be saved?"
        emptyText: "No folders in here. The report can still be saved here."
        onUp: screen.app.reportUp()
        onBrowse: function(path) { screen.app.reportBrowse(path) }
        onTurned: function(delta) { screen.app.reportFolderTurn(delta) }
        onCancel: screen.app.reportCancelExport()
        onSaveHere: screen.app.reportSaveHere()
    }
}
