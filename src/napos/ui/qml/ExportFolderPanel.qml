pragma ComponentBehavior: Bound
import QtQuick

// Shared folder-picker panel and busy overlay for exporting CSV files.
Item {
    id: panel
    property var files: ({})
    property string fileName: ""
    property string heading: ""
    property string emptyText: "No folders here."
    readonly property bool busy: !!(panel.files && panel.files.busy)
    signal up()
    signal browse(string path)
    signal turned(int delta)
    signal cancel()
    signal saveHere()

    anchors.fill: parent

    Item {
        y: 120
        Label {
            x: 16
            y: -48
            width: 992
            font.pixelSize: 22
            font.bold: true
            text: panel.heading
        }
        FolderList {
            x: 8
            f: panel.files || ({})
            empty: panel.emptyText
            onUp: panel.up()
            onPicked: function(path) { panel.browse(path) }
            onRoot: function(path) { panel.browse(path) }
            onTurned: function(delta) { panel.turned(delta) }
        }
        Column {
            x: 624
            width: 392
            spacing: 16
            Label { width: 392; font.bold: true; text: "File" }
            Label { width: 392; wrapMode: Text.WrapAnywhere; text: panel.fileName }
            Label { width: 392; wrapMode: Text.WordWrap; color: "#4a545e"; text: "If there is one of that name already, this one gets a number and nothing is replaced." }
            Label { width: 392; wrapMode: Text.WordWrap; color: "#4a545e"; text: "The file is not encrypted: anyone who has it can read it." }
            Label { width: 392; wrapMode: Text.WordWrap; font.bold: true; color: "#a3261b"; text: panel.files ? (panel.files.error || "") : "" }
        }
        // Nothing lies where Export CSV was or will be, so a double tap neither cancels nor starts again.
        Btn { x: 624; y: 392; width: 392; height: 64; text: "Cancel"; enabled: !panel.busy; onTapped: panel.cancel() }
        Btn { x: 624; y: 480; width: 392; height: 64; primary: true; text: "Save here"; enabled: !panel.busy; onTapped: panel.saveHere() }
    }

    // Busy overlay while off-UI-thread work runs
    BusyOverlay {
        active: panel.busy
        text: (panel.files && panel.files.busyText) || ""
    }
}
