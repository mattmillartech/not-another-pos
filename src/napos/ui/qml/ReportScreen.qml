pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var r: screen.v.reports || ({})
    property string mode: screen.r.mode || ""

    Component { id: reportSetup; ReportSetup { app: screen.app } }
    Component { id: reportTable; ReportTable { app: screen.app } }

    Header { app: screen.app; title: "ADMIN  \u00b7  Reports"; admin: true; bannerRight: 688 }
    Btn { x: 696; y: 4; width: 144; height: 48; text: "Admin"; enabled: !(screen.r.files && screen.r.files.busy); onTapped: screen.app.go("admin") }
    Btn { x: 848; y: 4; width: 168; height: 48; text: "Back to sales"; enabled: !(screen.r.files && screen.r.files.busy); onTapped: screen.app.go("sell") }
    Row {
        x: 8
        y: 64
        spacing: 8
        visible: screen.mode === "setup"
        Repeater {
            model: [["sales", "Sales"], ["vouchers", "Voucher claim"], ["payouts", "Payouts"], ["close", "Close day"]]
            Btn {
                required property var modelData
                width: 246
                selected: screen.r.report === modelData[0]
                text: modelData[1]
                onTapped: modelData[0] === "close" ? screen.app.go("close") : screen.app.reportTab(modelData[0])
            }
        }
    }
    Loader {
        anchors.fill: parent
        sourceComponent: screen.mode === "setup" ? reportSetup : screen.mode === "table" ? reportTable : null
    }

    // ----- where to save it -----
    Item {
        y: 120
        visible: screen.mode === "files"
        Label { x: 16; y: -48; width: 992; font.pixelSize: 22; font.bold: true; text: "Where should the report be saved?" }
        FolderList {
            x: 8
            f: screen.r.files || ({})
            empty: "No folders in here. The report can still be saved here."
            onUp: screen.app.reportUp()
            onPicked: function(path) { screen.app.reportBrowse(path) }
            onRoot: function(path) { screen.app.reportBrowse(path) }
            onTurned: function(delta) { screen.app.reportFolderTurn(delta) }
        }
        Column {
            x: 624
            width: 392
            spacing: 16
            Label { width: 392; font.bold: true; text: "File" }
            Label { width: 392; wrapMode: Text.WrapAnywhere; text: screen.r.fileName || "" }
            Label { width: 392; wrapMode: Text.WordWrap; color: "#4a545e"; text: "If there is one of that name already, this one gets a number and nothing is replaced." }
            Label { width: 392; wrapMode: Text.WordWrap; color: "#4a545e"; text: "The file is not encrypted: anyone who has it can read it." }
            Label { width: 392; wrapMode: Text.WordWrap; font.bold: true; color: "#a3261b"; text: screen.r.files ? screen.r.files.error : "" }
        }
        // Nothing lies where Export CSV was or will be, so a double tap neither cancels nor starts again.
        Btn { x: 624; y: 392; width: 392; height: 64; text: "Cancel"; enabled: !(screen.r.files && screen.r.files.busy); onTapped: screen.app.reportCancelExport() }
        Btn { x: 624; y: 480; width: 392; height: 64; primary: true; text: "Save here"; enabled: !(screen.r.files && screen.r.files.busy); onTapped: screen.app.reportSaveHere() }
    }
}
