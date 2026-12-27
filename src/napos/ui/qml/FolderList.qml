pragma ComponentBehavior: Bound
import QtQuick

// Folders on this computer or a USB stick, gone through by touch, with the files in them where the screen wants those.
Item {
    id: list
    property var f: ({})
    property string empty: "No folders here."
    signal up()
    signal root(string path)
    signal picked(string path)
    signal turned(int delta)
    width: 600; height: 640
    Row {
        spacing: 8
        Btn { width: 88; height: 48; text: "Up"; enabled: !!list.f.canUp && !list.f.busy; onTapped: list.up() }
        Repeater {
            model: list.f.roots || []
            Btn {
                required property var modelData
                width: 162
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
        font.pixelSize: 16
        color: "#374151"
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
        color: "#4a5568"
        text: list.empty
    }
    Row {
        y: 576
        spacing: 8
        Btn { width: 160; height: 64; text: "Previous"; enabled: list.f.filePage > 0 && !list.f.busy; onTapped: list.turned(-1) }
        Label {
            width: 264; height: 64
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            text: "Page " + ((list.f.filePage || 0) + 1) + " of " + (list.f.filePages || 1)
        }
        Btn { width: 160; height: 64; text: "Next"; enabled: (list.f.filePage || 0) + 1 < (list.f.filePages || 1) && !list.f.busy; onTapped: list.turned(1) }
    }
}
