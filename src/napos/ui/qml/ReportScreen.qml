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
    AdminNavBar { app: screen.app; active: "reports"; navEnabled: !(screen.r.files && screen.r.files.busy) }
    Row {
        x: 8
        y: 118
        spacing: 8
        visible: screen.mode === "setup" || screen.mode === "closes"
        Repeater {
            model: [["sales", "Sales"], ["vouchers", "Voucher claim"], ["payouts", "Payouts"], ["closes", "Day closes"], ["close", "Close day"]]
            Btn {
                width: 195
                height: 48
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
    Item {
        y: 120
        visible: screen.mode === "files"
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
            spacing: 12
            Label { width: 392; font.pixelSize: 20; font.bold: true; wrapMode: Text.WordWrap; text: "Where should the report be saved?" }
            Label { width: 392; font.bold: true; text: "File" }
            Label { width: 392; wrapMode: Text.WrapAnywhere; text: screen.r.fileName || "" }
            Label { width: 392; wrapMode: Text.WordWrap; color: "#4a545e"; text: "If there is one of that name already, this one gets a number and nothing is replaced." }
            Label { width: 392; wrapMode: Text.WordWrap; color: "#4a545e"; text: "The file is not encrypted: anyone who has it can read it." }
            Label { width: 392; wrapMode: Text.WordWrap; font.bold: true; color: "#a3261b"; text: screen.r.files ? screen.r.files.error : "" }
        }
        // Nothing lies where Export CSV was or will be, so a double tap neither cancels nor starts again.
        Btn { x: 624; y: 424; width: 392; height: 64; text: "Cancel"; enabled: !(screen.r.files && screen.r.files.busy); onTapped: screen.app.reportCancelExport() }
        Btn { x: 624; y: 500; width: 392; height: 64; primary: true; text: "Save here"; enabled: !(screen.r.files && screen.r.files.busy); onTapped: screen.app.reportSaveHere() }
    }

    // Busy overlay while off-UI-thread work runs
    Rectangle {
        anchors.fill: parent
        visible: !!(screen.r.files && screen.r.files.busy)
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
                text: (screen.r.files && screen.r.files.busyText) || "Working..."
            }
        }
    }
}
