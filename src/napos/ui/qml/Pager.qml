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
    signal turned(int delta)

    spacing: 8
    Btn { width: pager.buttonWidth; height: pager.barHeight; text: pager.prevText; enabled: pager.page > 0; onTapped: pager.turned(-1) }
    Label { width: pager.labelWidth; height: pager.barHeight; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter; text: "Page " + (pager.page + 1) + " of " + pager.pages }
    Btn { width: pager.buttonWidth; height: pager.barHeight; text: pager.nextText; enabled: pager.page + 1 < pager.pages; onTapped: pager.turned(1) }
}
