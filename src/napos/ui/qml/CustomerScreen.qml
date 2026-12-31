pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts

// The screen facing the customer. It reads only app.customer and the weight being taken.
Rectangle {
    id: screen
    required property Controller app
    readonly property var c: screen.app.customer
    readonly property var w: screen.app.weighing
    readonly property bool weighingNow: !!w.weighed && c.mode !== "done"
    width: 1024
    height: 768
    color: Theme.windowBg
    readonly property var activeTheme: screen.app.theme
    onActiveThemeChanged: Theme.applyPalette(screen.activeTheme)
    Component.onCompleted: Theme.applyPalette(screen.activeTheme)

    Rectangle {
        objectName: "customerCanvas"
        anchors.centerIn: parent
        width: 1024
        height: 768
        scale: Math.min(parent.width / width, parent.height / height)
        color: Theme.canvasBg
        clip: true

        Rectangle {
            objectName: "customerHeaderBar"
            width: parent.width
            height: 96
            color: Theme.selected
            Row {
                anchors.centerIn: parent
                spacing: 16
                Rectangle {
                    visible: !!(screen.c.logoSource)
                    width: 120
                    height: 72
                    radius: Theme.radiusMd
                    color: Theme.surface
                    anchors.verticalCenter: parent.verticalCenter
                    Image {
                        objectName: "customerBrandLogo"
                        anchors.fill: parent
                        anchors.margins: 6
                        fillMode: Image.PreserveAspectFit
                        smooth: true
                        source: screen.c.logoSource || ""
                    }
                }
                Label {
                    width: screen.c.logoSource ? 820 : 976
                    anchors.verticalCenter: parent.verticalCenter
                    horizontalAlignment: screen.c.logoSource ? Text.AlignLeft : Text.AlignHCenter
                    font.pixelSize: 40
                    font.bold: true
                    elide: Text.ElideRight
                    color: Theme.textOnDark
                    text: screen.c.shop
                }
            }
        }

        Label {
            visible: screen.c.mode === "idle" && !screen.weighingNow
            anchors.centerIn: parent
            font.pixelSize: 56
            text: "Welcome"
        }

        Column {
            visible: screen.c.mode === "done"
            anchors.centerIn: parent
            spacing: 20
            Label { width: 976; horizontalAlignment: Text.AlignHCenter; font.pixelSize: 56; font.bold: true; text: "Thank you" }
            Label {
                width: 976
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: 40
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 22
                font.features: ({ "tnum": 1 })
                text: "Total " + (screen.c.total || "")
            }
            Label {
                visible: !!screen.c.roundedNote
                width: 976
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: 24
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 16
                color: Theme.textMuted
                font.features: ({ "tnum": 1 })
                text: screen.c.roundedNote || ""
            }
            Label {
                visible: !!screen.c.hasChange
                width: 976
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: 72
                font.bold: true
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 28
                font.features: ({ "tnum": 1 })
                text: "Change " + (screen.c.change || "")
            }
        }

        Column {
            visible: screen.c.mode === "sale"
            x: 24
            y: 108
            width: 976
            spacing: 6
            Label {
                visible: !!screen.c.earlier
                width: 976
                font.pixelSize: 20
                color: Theme.textMuted
                text: "and " + screen.c.earlier + " earlier"
            }
            Rectangle {
                width: 976
                height: basketRows.implicitHeight
                visible: (screen.c.lines || []).length > 0
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle
                Column {
                    id: basketRows
                    width: parent.width
                    Repeater {
                        model: screen.c.lines || []
                        Item {
                            id: lineRow
                            required property var modelData
                            required property int index
                            readonly property string subText: modelData.detail && modelData.weights
                                ? modelData.detail + "  \u00b7  " + modelData.weights
                                : (modelData.detail || modelData.weights || "")
                            width: 976
                            height: 68
                            Rectangle {
                                visible: lineRow.index > 0
                                x: 20
                                width: 936
                                height: 1
                                color: Theme.divider
                            }
                            Label {
                                x: 20
                                y: lineRow.subText ? 8 : 19
                                width: 560
                                font.pixelSize: 24
                                font.bold: true
                                text: lineRow.modelData.name || ""
                            }
                            Label {
                                visible: !!lineRow.subText
                                x: 20
                                y: 39
                                width: 560
                                font.pixelSize: 17
                                color: Theme.textMuted
                                font.features: ({ "tnum": 1 })
                                text: lineRow.subText
                            }
                            Label {
                                x: 596
                                anchors.verticalCenter: parent.verticalCenter
                                width: 176
                                horizontalAlignment: Text.AlignHCenter
                                font.pixelSize: 22
                                fontSizeMode: Text.HorizontalFit
                                minimumPixelSize: 14
                                color: Theme.textMuted
                                font.features: ({ "tnum": 1 })
                                text: lineRow.modelData.quantity || ""
                            }
                            Label {
                                anchors.right: parent.right
                                anchors.rightMargin: 20
                                anchors.verticalCenter: parent.verticalCenter
                                width: 172
                                horizontalAlignment: Text.AlignRight
                                font.pixelSize: 24
                                font.bold: true
                                fontSizeMode: Text.HorizontalFit
                                minimumPixelSize: 16
                                font.features: ({ "tnum": 1 })
                                text: lineRow.modelData.total || ""
                            }
                        }
                    }
                }
            }
        }

        // The weight as it is taken, so that the customer can watch it.
        Rectangle {
            objectName: "weighingCard"
            visible: screen.weighingNow
            x: 24
            height: screen.w.hasTare ? 108 : 88
            y: screen.c.mode === "idle" ? 96 + Math.round((768 - 96 - height) / 2) : 614 - height
            width: 976
            radius: Theme.radiusMd
            color: Theme.surface
            border.width: 2
            border.color: Theme.selected
            Column {
                x: 20
                anchors.verticalCenter: parent.verticalCenter
                width: 680
                spacing: 2
                Label {
                    width: parent.width
                    font.pixelSize: 22
                    font.bold: true
                    font.features: ({ "tnum": 1 })
                    text: (screen.w.name || "") + "  \u00b7  " + (screen.w.price || "")
                }
                Label {
                    visible: !!screen.w.hasTare
                    width: parent.width
                    font.pixelSize: 18
                    color: Theme.textMuted
                    font.features: ({ "tnum": 1 })
                    text: "Gross " + (screen.w.grossText || "") + "  \u2212  Tare " + (screen.w.tareText || "") + (screen.w.tareSource ? " (" + screen.w.tareSource + ")" : "")
                }
                Label {
                    width: parent.width
                    font.pixelSize: 28
                    font.bold: true
                    font.features: ({ "tnum": 1 })
                    text: "Net " + (screen.w.netText || "")
                }
            }
            Label {
                anchors.right: parent.right
                anchors.rightMargin: 20
                anchors.verticalCenter: parent.verticalCenter
                width: 240
                horizontalAlignment: Text.AlignRight
                font.pixelSize: 40
                font.bold: true
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 20
                font.features: ({ "tnum": 1 })
                text: screen.w.total || ""
            }
        }

        Rectangle {
            visible: screen.c.mode === "sale"
            x: 24
            y: 626
            width: 976
            height: 128
            color: "transparent"
            Rectangle { width: parent.width; height: 2; color: Theme.borderSubtle }
            RowLayout {
                anchors.fill: parent
                anchors.topMargin: 10
                spacing: 24

                Column {
                    Layout.preferredWidth: 396
                    Layout.maximumWidth: 396
                    Layout.alignment: Qt.AlignBottom | Qt.AlignLeft
                    spacing: 4
                    Label {
                        width: 396
                        font.pixelSize: 22
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 14
                        color: Theme.textMuted
                        font.features: ({ "tnum": 1 })
                        text: "Subtotal  " + (screen.c.subtotal || "")
                    }
                    Label {
                        visible: !!screen.c.discount
                        width: 396
                        font.pixelSize: 22
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 14
                        color: Theme.textMuted
                        font.features: ({ "tnum": 1 })
                        text: "Sale discount  " + (screen.c.discount || "")
                    }
                    Label {
                        visible: !!screen.c.tax
                        width: 396
                        font.pixelSize: 22
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 14
                        color: Theme.textMuted
                        font.features: ({ "tnum": 1 })
                        text: screen.c.tax ? "Tax  " + screen.c.tax : ""
                    }
                }

                Column {
                    readonly property bool compactTotal: (!!screen.c.cashRounded || !!screen.c.hasPending) && !!screen.c.paid
                    Layout.fillWidth: true
                    Layout.maximumWidth: 556
                    Layout.alignment: Qt.AlignBottom | Qt.AlignRight
                    spacing: 4
                    Label {
                        width: parent.width
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: parent.compactTotal ? 44 : 52
                        font.bold: true
                        color: Theme.selected
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 22
                        font.features: ({ "tnum": 1 })
                        text: "Total " + (screen.c.total || "")
                    }
                    Label {
                        visible: !!screen.c.cashRounded
                        width: parent.width
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: 20
                        font.bold: true
                        color: Theme.textSecondary
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 13
                        font.features: ({ "tnum": 1 })
                        text: "Cash due (rounded) " + (screen.c.cashDue || "")
                    }
                    Label {
                        visible: !!screen.c.hasPending
                        width: parent.width
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: 20
                        font.bold: true
                        color: Theme.warningText
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 13
                        font.features: ({ "tnum": 1 })
                        text: "Waiting for " + (screen.c.pendingMethod || "card") + "  \u00b7  " + (screen.c.pending || "")
                    }
                    Label {
                        visible: !!screen.c.paid
                        width: parent.width
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: 20
                        color: Theme.textMuted
                        fontSizeMode: Text.HorizontalFit
                        minimumPixelSize: 13
                        font.features: ({ "tnum": 1 })
                        text: "Paid " + (screen.c.paid || "") + "  \u00b7  Still to pay " + (screen.c.due || "")
                    }
                }
            }
        }
    }
}
