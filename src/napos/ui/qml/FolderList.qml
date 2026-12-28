pragma ComponentBehavior: Bound
import QtQuick

// Folders on this computer or a USB stick, gone through by touch, with the files in them where the screen wants those.
Item {
    id: list
    property var f: ({})
    property string empty: "No folders here."
    property int listWidth: 600
    readonly property int rootCount: Math.max((f.roots || []).length, 1)
    readonly property int rootWidth: Math.min(162, Math.floor((listWidth - 88 - rootCount * 8) / rootCount))
    readonly property int pagerBtnWidth: listWidth < 540 ? 128 : 160
    signal up()
    signal root(string path)
    signal picked(string path)
    signal turned(int delta)
    width: listWidth; height: 640
    Row {
        spacing: 8
        Btn { width: 88; height: 48; text: "Up"; enabled: !!list.f.canUp && !list.f.busy; onTapped: list.up() }
        Repeater {
            model: list.f.roots || []
            Btn {
                required property var modelData
                width: list.rootWidth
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
        width: list.listWidth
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
                width: list.listWidth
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
        width: list.listWidth
        wrapMode: Text.WordWrap
        color: "#4a5568"
        text: list.empty
    }
    Row {
        y: 576
        spacing: 8
        Btn { width: list.pagerBtnWidth; height: 64; text: "Previous"; enabled: list.f.filePage > 0 && !list.f.busy; onTapped: list.turned(-1) }
        Label {
            width: list.listWidth - 2 * list.pagerBtnWidth - 16; height: 64
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            text: "Page " + ((list.f.filePage || 0) + 1) + " of " + (list.f.filePages || 1)
        }
        Btn { width: list.pagerBtnWidth; height: 64; text: "Next"; enabled: (list.f.filePage || 0) + 1 < (list.f.filePages || 1) && !list.f.busy; onTapped: list.turned(1) }
    }
}
