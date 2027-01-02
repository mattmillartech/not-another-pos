pragma ComponentBehavior: Bound
import QtQuick

Row {
    id: bar
    property var presets: [["all", "All", 64], ["today", "Today", 84], ["yesterday", "Yesterday", 116], ["week", "7 days", 84]]
    property string datePreset: "all"
    property string actionText: "Search"
    property string actionObjectName: ""
    property bool actionSelected: false
    property int actionWidth: 140
    property bool filtered: false
    property int resetWidth: 72
    property int buttonHeight: 48
    property int fontSize: Theme.fontMd

    signal presetSelected(string key)
    signal actionTapped()
    signal resetTapped()

    spacing: Theme.spaceSm

    Repeater {
        model: bar.presets
        Btn {
            required property var modelData
            width: modelData[2]
            height: bar.buttonHeight
            size: bar.fontSize
            selected: (bar.datePreset || "all") === modelData[0]
            text: modelData[1]
            onTapped: bar.presetSelected(modelData[0])
        }
    }
    Btn {
        objectName: bar.actionObjectName
        width: bar.actionWidth
        height: bar.buttonHeight
        size: bar.fontSize
        selected: bar.actionSelected
        text: bar.actionText
        onTapped: bar.actionTapped()
    }
    Btn {
        width: bar.resetWidth
        height: bar.buttonHeight
        size: bar.fontSize
        enabled: bar.filtered
        text: "Reset"
        onTapped: bar.resetTapped()
    }
}
