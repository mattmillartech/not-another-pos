pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: btn
    property alias text: label.text
    property string rightText: ""
    property string badgeText: ""
    property color badgeColor: Theme.warningSurface
    property color badgeTextColor: Theme.warningText
    property string note: ""  // a smaller second line under the words
    property string reason: ""
    readonly property bool showReason: !enabled && reason !== ""
    property bool primary: false
    property bool selected: false
    property bool checkable: false
    property bool danger: false
    property bool warning: false
    property int size: Theme.fontBody
    property int minimumLabelSize: Theme.fontSm
    signal tapped()
    signal pressed()
    signal pointerTapped()
    signal keyTapped()
    width: 120
    height: 56
    radius: Theme.radiusMd
    readonly property bool down: enabled && area.pressed
    readonly property bool armed: danger && selected
    readonly property bool warned: warning && selected
    readonly property bool darkFace: primary || armed || (selected && !warned)
    readonly property bool compactNote: note !== "" && !showReason && height <= 48
    readonly property int noteBottomMargin: height <= 48 ? 5 : 6
    activeFocusOnTab: btn.enabled && btn.visible
    Accessible.role: Accessible.Button
    Accessible.name: btn.text !== "" && btn.rightText !== ""
        ? btn.text + ", " + btn.rightText
        : (btn.text !== "" ? btn.text : btn.rightText)
    Accessible.description: btn.showReason ? btn.reason : ""
    Accessible.checkable: btn.checkable
    Accessible.checked: btn.selected
    Accessible.focusable: btn.enabled && btn.visible
    Accessible.focused: btn.activeFocus
    Accessible.pressed: btn.down
    Accessible.ignored: !btn.visible
    Keys.onReturnPressed: function(event) {
        if (!btn.enabled) return
        event.accepted = true
        if (!event.isAutoRepeat) {
            btn.keyTapped()
            btn.tapped()
        }
    }
    Keys.onEnterPressed: function(event) {
        if (!btn.enabled) return
        event.accepted = true
        if (!event.isAutoRepeat) {
            btn.keyTapped()
            btn.tapped()
        }
    }
    Keys.onSpacePressed: function(event) {
        if (!btn.enabled) return
        event.accepted = true
        if (!event.isAutoRepeat) {
            btn.keyTapped()
            btn.tapped()
        }
    }
    color: !enabled ? Theme.surfaceDisabled
        : armed ? (down ? Theme.dangerPressed : Theme.danger)
        : warned ? (down ? Theme.warningSurfacePressed : Theme.warningSurface)
        : primary ? (down ? Theme.primaryPressed : Theme.primary)
        : selected ? (down ? Theme.selectedPressed : Theme.selected)
        : danger ? (down ? Theme.dangerSurfacePressed : Theme.surface)
        : down ? Theme.surfacePressed : Theme.surface
    readonly property color edge: armed ? Theme.dangerEdge : danger ? Theme.danger
        : warned ? Theme.warningBorder
        : primary ? Theme.primaryEdge : selected ? Theme.selectedEdge : Theme.border
    border.color: !enabled ? Theme.disabledBorder : edge
    border.width: danger ? 2 : 1
    // A darker bottom edge gives the button depth; pressing it in shrinks the edge and drops the words.
    // Clip a full-height rounded rectangle to the bottom strip so the accent matches the button's exact corner arc.
    Item {
        objectName: "btnEdge"
        visible: btn.enabled
        clip: true
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: btn.down ? 1 : 3

        Rectangle {
            objectName: "btnEdgeFill"
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            height: btn.height
            radius: btn.radius
            color: btn.edge
        }
    }
    Rectangle {
        id: checkBox
        objectName: "btnCheckBox"
        visible: btn.checkable
        anchors.left: parent.left
        anchors.leftMargin: 12
        anchors.verticalCenter: parent.verticalCenter
        width: 22
        height: 22
        radius: 4
        color: btn.selected ? "#26ffffff" : "transparent"
        border.width: btn.selected ? 0 : 1
        border.color: Theme.border
        Text {
            anchors.centerIn: parent
            visible: btn.selected
            textFormat: Text.PlainText
            text: "\u2713"
            font.pixelSize: 15
            font.bold: true
            color: Theme.textOnDark
        }
    }
    Text {
        id: label
        objectName: "btnLabel"
        textFormat: Text.PlainText
        anchors.left: parent.left
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.right: btn.badgeText !== "" ? badgePill.left : btn.rightText ? rightLabel.left : parent.right
        anchors.leftMargin: btn.checkable ? 44 : btn.rightText ? 12 : 4
        anchors.rightMargin: (btn.rightText || btn.badgeText !== "") ? 8 : 4
        anchors.topMargin: (btn.compactNote ? 3 : 4) + (btn.down ? 2 : 0)
        anchors.bottomMargin: (btn.showReason ? reasonLabel.height + 6 : btn.note !== "" ? btn.noteBottomMargin + noteLabel.height + (btn.compactNote ? 1 : 2) : 4) - (btn.down ? 2 : 0)
        horizontalAlignment: btn.rightText ? Text.AlignLeft : Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        wrapMode: btn.rightText ? Text.NoWrap : Text.WordWrap
        maximumLineCount: btn.rightText || btn.compactNote ? 1 : btn.showReason || btn.note ? 2 : 3
        elide: Text.ElideRight
        font.pixelSize: btn.size
        fontSizeMode: btn.rightText ? Text.FixedSize : Text.Fit
        minimumPixelSize: btn.compactNote ? Theme.fontXs : btn.minimumLabelSize
        font.bold: btn.primary || btn.armed || btn.warned
        color: !btn.enabled ? Theme.textDisabled : btn.warned ? Theme.warningText : btn.primary || btn.selected ? Theme.textOnDark : btn.danger ? Theme.danger : Theme.textPrimary
    }
    Rectangle {
        id: badgePill
        objectName: "btnBadge"
        visible: btn.badgeText !== ""
        anchors.right: btn.rightText ? rightLabel.left : parent.right
        anchors.rightMargin: 10
        anchors.verticalCenter: parent.verticalCenter
        height: 26
        width: badgeLabel.implicitWidth + 16
        radius: 13
        color: btn.badgeColor
        Text {
            id: badgeLabel
            anchors.centerIn: parent
            textFormat: Text.PlainText
            text: btn.badgeText
            font.pixelSize: Theme.fontXs
            font.bold: true
            color: btn.badgeTextColor
        }
    }
    Text {
        id: reasonLabel
        visible: btn.showReason
        textFormat: Text.PlainText
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 4
        // A tall button has room for two lines at the 14 px floor; font widths differ between systems.
        height: btn.height >= 64 ? 36 : Math.min(28, Math.round((btn.height - 10) * 0.42))
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
        wrapMode: Text.WordWrap
        maximumLineCount: 2
        elide: Text.ElideRight
        font.pixelSize: Theme.fontSm
        color: Theme.textSubtle
        text: btn.reason
    }
    Text {
        id: noteLabel
        objectName: "btnNote"
        visible: btn.note !== "" && !btn.showReason
        textFormat: Text.PlainText
        anchors.left: label.left
        anchors.right: label.right
        anchors.bottom: parent.bottom
        anchors.bottomMargin: btn.noteBottomMargin - (btn.down ? 2 : 0)
        height: btn.height <= 48 ? 14 : 15
        horizontalAlignment: label.horizontalAlignment
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        font.pixelSize: Theme.fontXs
        color: !btn.enabled ? Theme.textDisabled : btn.warned ? Theme.warningText : btn.primary || btn.selected ? Theme.textOnDark : Theme.textMuted
        text: btn.note
    }
    Text {
        id: rightLabel
        objectName: "btnRightLabel"
        visible: btn.rightText !== ""
        text: btn.rightText
        textFormat: Text.PlainText
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.bottom: parent.bottom
        anchors.rightMargin: 12
        anchors.topMargin: 4
        anchors.bottomMargin: 4
        horizontalAlignment: Text.AlignRight
        verticalAlignment: Text.AlignVCenter
        font.pixelSize: btn.size
        font.bold: btn.primary
        color: label.color
    }
    MouseArea {
        id: area
        anchors.fill: parent
        onPressed: btn.pressed()
        onClicked: {
            btn.pointerTapped()
            btn.tapped()
        }
    }
    Rectangle {
        objectName: "btnFocusRing"
        visible: btn.activeFocus
        anchors.fill: parent
        anchors.margins: 1
        radius: Math.max(0, btn.radius - 1)
        color: "transparent"
        border.width: 3
        border.color: btn.darkFace ? Theme.focusRingOnDark : Theme.focusRing
        z: 10
    }
}
