pragma ComponentBehavior: Bound
import QtQuick

// One group: tap products to put them in or take them out, rename it, or remove it.
Rectangle {
    id: editor
    required property Controller app
    property var g: ({})
    readonly property var s: editor.app.status
    y: 64
    width: 1024
    height: 704
    color: Theme.canvasBg
    // The second tap of a double tap that opened this must not change a member.
    onVisibleChanged: if (visible) justOpened.restart()
    Timer { id: justOpened; interval: Qt.styleHints.mouseDoubleClickInterval } // qmllint disable missing-property
    MouseArea { anchors.fill: parent }  // nothing under it is reached

    Row {
        x: 8
        width: 664
        height: 64
        spacing: 12
        Label {
            id: groupHeading
            objectName: "groupHeadingName"
            width: Math.max(0, Math.min(implicitWidth, parent.width - (groupCount.visible ? groupCount.implicitWidth + parent.spacing : 0)))
            height: parent.height
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontHeading
            font.bold: true
            text: "Group: " + (editor.g.name || "")
        }
        Label {
            id: groupCount
            objectName: "groupHeadingCount"
            visible: !!(editor.g.count || "")
            height: parent.height
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontMd
            color: Theme.textMuted
            elide: Text.ElideNone
            text: editor.g.count || ""
        }
    }
    Btn { x: 680; width: 160; height: 64; selected: !!editor.g.query; text: editor.g.query ? "Show all" : "Search"; onTapped: editor.app.picker.searchMembers() }
    Btn { x: 848; width: 168; height: 64; primary: true; text: "Done"; onTapped: editor.app.picker.closeGroup() }
    ChoiceButtons {
        x: 8
        y: 72
        model: editor.g.products || []
        onPicked: function(value) { if (!justOpened.running) editor.app.picker.toggleMember(value) }
    }
    Label {
        x: 8
        y: 200
        width: 1008
        visible: (editor.g.products || []).length === 0
        horizontalAlignment: Text.AlignHCenter
        color: Theme.textSubtle
        font.pixelSize: Theme.fontTitle
        text: "No matching products"
    }
    Pager {
        id: memberPager
        x: 8
        y: 576
        visible: (editor.g.pages || 1) > 1
        page: editor.g.page || 0
        pages: editor.g.pages || 1
        onTurned: function(delta) { editor.app.picker.turnMembers(delta) }
    }
    Label {
        objectName: "groupHelperLabel"
        x: memberPager.visible ? 620 : 8
        y: 576
        width: memberPager.visible ? 396 : 1008
        height: 56
        verticalAlignment: memberPager.visible ? Text.AlignVCenter : Text.AlignBottom
        wrapMode: Text.WordWrap
        font.pixelSize: Theme.fontMd
        maximumLineCount: 3
        font.bold: !!editor.s.message
        color: editor.g.members && !editor.s.message ? Theme.textMuted : Theme.danger
        text: editor.s.message ? editor.s.message : editor.g.members ? "Tap a product to put it in or take it out." : "Tap products to add them. A group with none is not kept."
    }
    Btn { x: 8; y: 640; width: 330; visible: !editor.g.removing; text: "Rename group"; onTapped: editor.app.picker.renameGroup() }
    Btn { x: 346; y: 640; width: 330; visible: !editor.g.removing; enabled: !!editor.g.members; danger: true; text: "Remove group"; onTapped: editor.app.picker.askRemoveGroup(true) }
    // Keep it takes the exact place of Remove group, so a double tap keeps the group.
    Btn { x: 346; y: 640; width: 330; visible: !!editor.g.removing; text: "Keep it"; onTapped: editor.app.picker.askRemoveGroup(false) }
    Btn { x: 684; y: 640; width: 330; visible: !!editor.g.removing; danger: true; selected: true; text: "Remove it"; onTapped: editor.app.picker.removeGroup() }
    Label {
        x: 8
        y: 640
        width: 330
        height: 56
        visible: !!editor.g.removing
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.WordWrap
        font.pixelSize: Theme.fontMd
        font.bold: true
        color: Theme.danger
        text: "Its products are kept, each on its own tile."
    }
}
