pragma ComponentBehavior: Bound
import QtQuick

// Folders on this computer or a USB stick, gone through by touch, with the files in them where the screen wants those.
Item {
    id: list
    property var f: ({})
    property string empty: "No folders here."
    property bool showRefresh: false
    signal up()
    signal refresh()
    signal root(string path)
    signal picked(string path)
    signal turned(int delta)
    width: 600; height: 640
    Row {
        spacing: 8
        Btn { width: 72; height: 48; text: "Up"; enabled: !!list.f.canUp && !list.f.busy; onTapped: list.up() }
        Btn { width: 96; height: 48; size: 16; visible: list.showRefresh; text: "Refresh"; enabled: !list.f.busy; onTapped: list.refresh() }
        Repeater {
            model: list.f.roots || []
            Btn {
                required property var modelData
                width: 132
                height: 48
                size: 16
                selected: list.f.folder === modelData.path
                text: modelData.label
                enabled: !list.f.busy
                onTapped: list.root(modelData.path)
            }
        }
    }
    Label {
        y: 56
        width: 600
        height: 32
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: Theme.fontMd
        color: Theme.textSecondary
        elide: Text.ElideLeft
        text: "Folder: " + (list.f.folderLabel || list.f.folder || "")
    }
    Column {
        y: 96
        spacing: 8
        Repeater {
            model: list.f.entries || []
            Btn {
                required property var modelData
                width: 600
                height: 64
                size: 18
                text: modelData.isDir ? ("[Folder]  " + modelData.name) : modelData.name
                enabled: !list.f.busy
                onTapped: list.picked(modelData.path)
            }
        }
    }
    Label {
        visible: (list.f.entries || []).length === 0
        y: 120
        width: 600
        wrapMode: Text.WordWrap
        color: Theme.textMuted
        text: list.empty
    }
    Pager {
        y: 576
        page: list.f.filePage || 0
        pages: list.f.filePages || 1
        buttonWidth: 160
        labelWidth: 264
        barHeight: 64
        controlsEnabled: !list.f.busy
        onTurned: function(delta) { list.turned(delta) }
    }
}
