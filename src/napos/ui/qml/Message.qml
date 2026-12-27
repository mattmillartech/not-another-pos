import QtQuick

// What the till last said: an error or a warning in red, what went well in green.
Label {
    id: msg
    required property var app
    wrapMode: Text.WordWrap
    color: msg.app.view.messageGood ? "#14633f" : "#a3261b"
    font.bold: true
    text: msg.app.view.message
}
