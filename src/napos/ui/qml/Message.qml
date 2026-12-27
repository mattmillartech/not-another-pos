import QtQuick

// What the till last said: an error or a warning in red, what went well in green.
Label {
    wrapMode: Text.WordWrap
    color: app.view.messageGood ? "#14633f" : "#a3261b"
    font.bold: true
    text: app.view.message
}
