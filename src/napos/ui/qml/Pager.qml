pragma ComponentBehavior: Bound
import QtQuick

Row {
    id: pager
    property int page: 0
    property int pages: 1
    property string prevText: "Previous"
    property string nextText: "Next"
    property int buttonWidth: 196
    property int labelWidth: 192
    property int barHeight: 56
    property bool controlsEnabled: true
    property string pageText: "Page " + (pager.page + 1) + " of " + pager.pages
    signal turned(int delta)

    spacing: Theme.spaceSm
    Btn { width: pager.buttonWidth; height: pager.barHeight; text: pager.prevText; enabled: pager.controlsEnabled && pager.page > 0; onTapped: pager.turned(-1) }
    Label { fontSizeMode: Text.HorizontalFit; minimumPixelSize: 10; width: pager.labelWidth; height: pager.barHeight; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; text: pager.pageText }
    Btn { width: pager.buttonWidth; height: pager.barHeight; text: pager.nextText; enabled: pager.controlsEnabled && pager.page + 1 < pager.pages; onTapped: pager.turned(1) }
}
