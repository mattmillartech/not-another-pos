pragma ComponentBehavior: Bound
import QtQuick

Item {
    required property Controller app
    Component { id: reportSetupComponent; ReportSetup { app: screen.app } }
    Component { id: reportTableComponent; ReportTable { app: screen.app } }
    Component { id: reportClosesComponent; ReportCloses { app: screen.app } }
    Component { id: reportStocktakesComponent; ReportStocktakes { app: screen.app } }
    id: screen
    property var r: screen.app.reports.view
    property var st: screen.app.status
    property string mode: r.mode || ""
    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Reports"
        backText: screen.mode === "table" ? (screen.r.report === "stocktakes" ? "Stocktakes" : "Report setup") : screen.mode === "files" ? (screen.r.report === "closes" ? "Day closes" : screen.r.report === "stocktakes" ? "Stocktakes" : "Report") : "Admin"
        navEnabled: !(screen.r.files && screen.r.files.busy)
        onBack: {
            if (screen.mode === "table") screen.app.reports.reportChange()
            else if (screen.mode === "files") screen.app.reports.reportCancelExport()
            else screen.app.go("admin_home")
        }
    }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: screen.mode === "setup" || screen.mode === "closes" || screen.mode === "stocktakes"
        Repeater {
            model: [["sales", "Sales"], ["vouchers", "Voucher claim"], ["payouts", "Payouts"], ["closes", "Day closes"], ["stocktakes", "Stocktakes"], ["close", "Close day"]]
            Btn {
                required property var modelData
                width: 161
                selected: screen.r.report === modelData[0]
                text: modelData[1]
                onTapped: modelData[0] === "close" ? screen.app.go("close") : screen.app.reports.reportTab(modelData[0])
            }
        }
    }
    Loader {
        anchors.fill: parent
        sourceComponent: screen.mode === "setup" ? reportSetupComponent : screen.mode === "table" ? reportTableComponent : screen.mode === "closes" ? reportClosesComponent : screen.mode === "stocktakes" ? reportStocktakesComponent : null
    }

    // ----- where to save it -----
    Item {
        y: 120
        visible: screen.mode === "files"
        Label { x: 16; y: -48; width: 992; font.pixelSize: Theme.fontTitle; font.bold: true; text: "Where should the report be saved?" }
        FolderList {
            x: 8
            f: screen.r.files || ({})
            empty: "No folders in here. The report can still be saved here."
            onUp: screen.app.reports.reportUp()
            onPicked: function(path) { screen.app.reports.reportBrowse(path) }
            onRoot: function(path) { screen.app.reports.reportBrowse(path) }
            onTurned: function(delta) { screen.app.reports.reportFolderTurn(delta) }
        }
        Column {
            x: 624
            width: 392
            spacing: 16
            Label { width: 392; font.bold: true; text: "File" }
            Label { width: 392; wrapMode: Text.WrapAnywhere; text: screen.r.fileName || "" }
            Label { width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "If there is one of that name already, this one gets a number and nothing is replaced." }
            Label { width: 392; wrapMode: Text.WordWrap; color: Theme.textMuted; text: "The file is not encrypted: anyone who has it can read it." }
            Label { width: 392; wrapMode: Text.WordWrap; font.bold: true; color: Theme.danger; text: screen.r.files ? screen.r.files.error : "" }
        }
        // Nothing lies where Export CSV was or will be, so a double tap neither cancels nor starts again.
        Btn { x: 624; y: 392; width: 392; height: 64; text: "Cancel"; enabled: !(screen.r.files && screen.r.files.busy); onTapped: screen.app.reports.reportCancelExport() }
        Btn { x: 624; y: 480; width: 392; height: 64; primary: true; text: "Save here"; enabled: !(screen.r.files && screen.r.files.busy); onTapped: screen.app.reports.reportSaveHere() }
    }

    // Busy overlay while off-UI-thread work runs
    BusyOverlay {
        visible: !!(screen.r.files && screen.r.files.busy)
        text: (screen.r.files && screen.r.files.busyText) || "Working..."
    }
}
