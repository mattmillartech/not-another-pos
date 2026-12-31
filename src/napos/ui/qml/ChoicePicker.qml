pragma ComponentBehavior: Bound
import QtQuick

// The one way of choosing a category, group or supplier: it covers the screen under the header,
// lists them in pages of large buttons, and offers none, a new one and a search of the list.
Rectangle {
    id: picker
    required property Controller app
    property var p: ({})
    y: 64
    width: 1024
    height: 704
    color: Theme.canvasBg
    MouseArea { anchors.fill: parent }  // nothing under it is reached

    Label { x: 8; width: 664; height: 56; verticalAlignment: Text.AlignVCenter; font.pixelSize: Theme.fontHeading; font.bold: true; text: picker.p.title || "" }
    Btn { x: 680; width: 160; selected: !!picker.p.query; text: picker.p.query ? "Show all" : "Search"; onTapped: picker.app.picker.searchPicker() }
    Btn { x: 848; width: 168; text: "Cancel"; onTapped: picker.app.picker.closePicker() }
    ChoiceButtons {
        x: 8
        y: 72
        model: picker.p.choices || []
        onPicked: function(value) { picker.app.picker.choose(value) }
    }
    Label {
        x: 8
        y: 200
        width: 1008
        visible: (picker.p.choices || []).length === 0
        horizontalAlignment: Text.AlignHCenter
        color: Theme.textSubtle
        font.pixelSize: Theme.fontTitle
        text: picker.p.empty || ""
    }
    Pager {
        x: 8
        y: 576
        visible: (picker.p.pages || 1) > 1
        page: picker.p.page || 0
        pages: picker.p.pages || 1
        onTurned: function(delta) { picker.app.picker.turnPicker(delta) }
    }
    Label {
        x: 620; y: 576; width: 396; height: 56
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.WordWrap
        maximumLineCount: 3
        font.bold: true
        color: Theme.danger
        text: picker.app.status.message
    }
    Row {
        x: 8
        y: 640
        spacing: 8
        Btn {
            width: 330; height: 56
            visible: !!picker.p.noneLabel
            selected: !!picker.p.noneOn
            text: picker.p.noneLabel || ""
            onTapped: picker.app.picker.choose("")
        }
        Btn { width: 330; height: 56; visible: !!picker.p.newLabel; text: picker.p.newLabel || ""; onTapped: picker.app.picker.newChoice() }
        Btn { width: 330; height: 56; visible: !!picker.p.canManage; text: "Manage groups"; onTapped: picker.app.picker.manageGroups() }
    }
}
