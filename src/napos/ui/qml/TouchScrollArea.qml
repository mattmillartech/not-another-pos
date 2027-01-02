pragma ComponentBehavior: Bound
import QtQuick

Rectangle {
    id: root
    default property alias content: contentHolder.data
    readonly property Flickable viewport: flickable
    property alias flickableObjectName: flickable.objectName
    property alias thumbObjectName: scrollThumb.objectName
    property alias contentHeight: flickable.contentHeight
    property alias contentY: flickable.contentY

    property int viewportLeftPadding: 0
    property int viewportRightPadding: 0
    property int viewportTopPadding: 0
    property int viewportBottomPadding: 0

    property int thumbWidth: 6
    property int thumbRightMargin: 4
    property int thumbTrackPadding: 6

    property bool showLocalControls: true
    property bool controlsDivider: false
    property string subject: ""
    property int controlHeight: 48
    property int controlSpacing: 8
    property int controlTopMargin: 8
    property int controlHorizontalPadding: 0
    property int controlBottomPadding: 0
    property real pageStepFactor: 0.85

    readonly property real fullViewportHeight: Math.max(0, root.height - root.viewportTopPadding - root.viewportBottomPadding)
    readonly property bool overflowing: flickable.contentHeight > root.fullViewportHeight + 1 && root.fullViewportHeight > 0
    readonly property bool controlsShown: root.showLocalControls && root.overflowing
    readonly property real maximumOffset: Math.max(0, flickable.contentHeight - flickable.height)
    readonly property real controlsBarHeight: root.controlsShown
        ? (root.controlTopMargin + root.controlHeight + root.controlBottomPadding + (root.controlsDivider ? 1 : 0))
        : 0

    color: "transparent"
    border.width: 0
    border.color: "transparent"
    clip: true

    function resetScroll(): void {
        flickable.cancelFlick()
        flickable.contentY = 0
    }

    function clampScroll(): void {
        if (flickable.contentY > root.maximumOffset) {
            flickable.contentY = root.maximumOffset
        } else if (flickable.contentY < 0) {
            flickable.contentY = 0
        }
    }

    function pageBy(direction: int): void {
        flickable.cancelFlick()
        const step = Math.max(1, flickable.height * root.pageStepFactor)
        flickable.contentY = Math.max(0, Math.min(root.maximumOffset, flickable.contentY + direction * step))
    }

    Flickable {
        id: flickable
        anchors.top: parent.top
        anchors.topMargin: root.viewportTopPadding
        anchors.left: parent.left
        anchors.leftMargin: root.viewportLeftPadding
        anchors.right: parent.right
        anchors.rightMargin: root.viewportRightPadding
        anchors.bottom: root.controlsShown ? controlsContainer.top : parent.bottom
        anchors.bottomMargin: root.controlsShown ? 0 : root.viewportBottomPadding
        contentWidth: width
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        onContentHeightChanged: root.clampScroll()
        onHeightChanged: root.clampScroll()

        Item {
            id: contentHolder
            width: flickable.width
            height: root.contentHeight
        }
    }

    Rectangle {
        id: scrollThumb
        visible: root.overflowing
        anchors.right: parent.right
        anchors.rightMargin: root.thumbRightMargin
        width: root.thumbWidth
        radius: root.thumbWidth / 2
        color: Theme.scrollbarThumb
        readonly property real trackHeight: Math.max(0, flickable.height - root.thumbTrackPadding * 2)
        readonly property real maxScroll: Math.max(1, root.maximumOffset)
        height: visible
            ? Math.max(24, Math.round(trackHeight * Math.min(1, flickable.height / Math.max(1, flickable.contentHeight))))
            : 0
        y: flickable.y + root.thumbTrackPadding + Math.round(
            Math.max(0, Math.min(1, flickable.contentY / maxScroll)) * Math.max(0, trackHeight - height)
        )
    }

    Item {
        id: controlsContainer
        objectName: "touchScrollControls"
        visible: root.controlsShown
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: root.controlsBarHeight

        Rectangle {
            visible: root.controlsDivider
            anchors.top: parent.top
            anchors.left: parent.left
            anchors.right: parent.right
            height: 1
            color: Theme.borderSubtle
        }

        Row {
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            anchors.leftMargin: root.controlHorizontalPadding
            anchors.rightMargin: root.controlHorizontalPadding
            anchors.bottomMargin: root.controlBottomPadding
            spacing: root.controlSpacing

            Btn {
                objectName: "touchScrollUpBtn"
                width: (parent.width - root.controlSpacing) / 2
                height: root.controlHeight
                size: Theme.fontMd
                text: root.subject !== "" ? root.subject + " up" : "Up"
                enabled: flickable.contentY > 0.5
                onTapped: root.pageBy(-1)
            }

            Btn {
                objectName: "touchScrollDownBtn"
                width: (parent.width - root.controlSpacing) / 2
                height: root.controlHeight
                size: Theme.fontMd
                text: root.subject !== "" ? root.subject + " down" : "Down"
                enabled: flickable.contentY < root.maximumOffset - 0.5
                onTapped: root.pageBy(1)
            }
        }
    }
}
