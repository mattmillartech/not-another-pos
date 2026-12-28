import QtQuick

// What the till last said: an error or a warning in red, what went well in green.
Label {
    id: componentRoot
    required property var app
    wrapMode: Text.WordWrap
    color: componentRoot.app.view.messageGood ? "#14633f" : "#a3261b"
    font.bold: true
    text: componentRoot.app.view.message
}
