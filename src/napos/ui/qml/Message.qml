pragma ComponentBehavior: Bound
import QtQuick

// What the till last said: an error or a warning in red, what went well in green.
Label {
    id: componentRoot
    required property Controller app
    wrapMode: Text.WordWrap
    color: componentRoot.app.status.messageGood ? Theme.primary : Theme.danger
    font.bold: true
    text: componentRoot.app.status.message
}
