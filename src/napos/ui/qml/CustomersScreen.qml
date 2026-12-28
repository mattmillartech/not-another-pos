import QtQuick

// Customer directory: search, contact details, active status, and purchase history.
Item {
    id: screen
    required property var app
    property var v: screen.app.view
    property var c: v.customers || ({})
    property var one: c.one || ({})
    property bool picked: !!(one.id)

    readonly property string backTarget: topBar.backText
    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Customers"
        backText: "Admin"
        onBack: screen.app.go("admin_home")
    }

    // ----- Left pane: search, filters, paged directory list -----
    Row {
        x: 8
        y: 64
        spacing: 8
        Btn {
            objectName: "customersSearchBtn"
            width: 212
            height: 52
            size: Theme.fontMd
            selected: !!(screen.c.query)
            text: screen.c.query ? screen.c.query : "Search"
            onTapped: screen.app.customersSearch()
        }
        Btn {
            objectName: "customersActiveOnlyBtn"
            width: 196
            height: 52
            size: Theme.fontMd
            selected: !!(screen.c.activeOnly)
            text: screen.c.activeOnly ? "Active only" : "All customers"
            onTapped: screen.app.customersToggleActiveOnly()
        }
        Btn {
            objectName: "customersClearBtn"
            width: 72
            height: 52
            size: Theme.fontMd
            enabled: !!(screen.c.filtered)
            text: "Clear"
            onTapped: screen.app.customersClearFilters()
        }
    }

    Column {
        x: 8
        y: 124
        spacing: 8
        Repeater {
            model: screen.c.rows || []
            ListRow {
                objectName: "customerRow_" + modelData.id
                width: 496
                height: 68
                selected: !!modelData.on
                onTapped: screen.app.customerPick(modelData.id)
                Label {
                    x: 16
                    anchors.verticalCenter: parent.verticalCenter
                    width: modelData.detail ? 276 : 464
                    font.pixelSize: Theme.fontBody
                    font.bold: true
                    elide: Text.ElideRight
                    color: modelData.active ? Theme.textPrimary : Theme.textMuted
                    text: modelData.name || ""
                }
                Label {
                    visible: !!modelData.detail
                    x: 300
                    anchors.verticalCenter: parent.verticalCenter
                    width: 180
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontBodySm
                    elide: Text.ElideRight
                    color: Theme.textMuted
                    text: modelData.detail || ""
                }
            }
        }
    }

    Label {
        x: 16
        y: 140
        width: 480
        visible: (screen.c.rows || []).length === 0
        wrapMode: Text.WordWrap
        color: Theme.textMuted
        text: screen.c.filtered ? "No matching customers." : "No customers yet. Tap New customer to add one."
    }

    Pager {
        x: 8
        y: 704
        buttonWidth: 160
        labelWidth: 160
        barHeight: 56
        page: screen.c.page || 0
        pages: screen.c.pages || 1
        onTurned: function(delta) { screen.app.customersTurn(delta) }
    }

    // ----- Right pane: selected customer profile and purchase history -----
    Item {
        x: 520
        y: 64
        width: 496
        height: 596
        visible: screen.picked

        Label {
            x: 0
            y: 0
            width: 360
            height: 52
            verticalAlignment: Text.AlignVCenter
            font.pixelSize: Theme.fontHeading
            font.bold: true
            elide: Text.ElideRight
            color: Theme.textPrimary
            text: screen.one.name || ""
        }
        Btn {
            objectName: "customerRenameBtn"
            x: 368
            y: 0
            width: 128
            height: 52
            size: Theme.fontMd
            text: "Rename"
            onTapped: screen.app.customerRename()
        }

        Row {
            x: 0
            y: 60
            spacing: 8
            Btn {
                objectName: "customerPhoneBtn"
                width: 244
                height: 52
                size: Theme.fontMd
                text: screen.one.phone ? "Phone: " + screen.one.phone : "Add phone"
                onTapped: screen.app.customerEditPhone()
            }
            Btn {
                objectName: "customerEmailBtn"
                width: 244
                height: 52
                size: Theme.fontMd
                text: screen.one.email ? "Email: " + screen.one.email : "Add email"
                onTapped: screen.app.customerEditEmail()
            }
        }

        Row {
            x: 0
            y: 120
            spacing: 8
            Btn {
                objectName: "customerNoteBtn"
                width: 312
                height: 52
                size: Theme.fontMd
                text: screen.one.note ? "Note: " + screen.one.note : "Add note"
                onTapped: screen.app.customerEditNote()
            }
            Btn {
                objectName: "customerActiveStatusBtn"
                width: 176
                height: 52
                size: Theme.fontMd
                text: screen.one.active ? "Active: yes" : "Active: no"
                onTapped: screen.app.customerToggleActive()
            }
        }

        Label {
            x: 0
            y: 184
            width: 496
            font.pixelSize: Theme.fontBody
            font.bold: true
            color: Theme.textPrimary
            text: "Purchase history"
        }
        Label {
            objectName: "customerSummaryLabel"
            x: 0
            y: 210
            width: 496
            font.pixelSize: Theme.fontBodySm
            color: Theme.textMuted
            elide: Text.ElideRight
            text: screen.one.summary || ""
        }

        Column {
            x: 0
            y: 240
            spacing: 8
            Repeater {
                model: screen.one.history || []
                Rectangle {
                    width: 496
                    height: 68
                    radius: Theme.radiusMd
                    color: Theme.surface
                    border.color: Theme.border
                    Label {
                        x: 12
                        anchors.verticalCenter: parent.verticalCenter
                        width: 288
                        font.pixelSize: Theme.fontBodySm
                        elide: Text.ElideRight
                        color: Theme.textPrimary
                        text: modelData.label || ""
                    }
                    Label {
                        x: 306
                        anchors.verticalCenter: parent.verticalCenter
                        width: 92
                        horizontalAlignment: Text.AlignRight
                        font.pixelSize: Theme.fontMd
                        font.bold: true
                        font.features: ({ "tnum": 1 })
                        color: Theme.textPrimary
                        text: modelData.amount || ""
                    }
                    Btn {
                        objectName: "customerOpenSale_" + modelData.saleId
                        x: 406
                        y: 10
                        width: 80
                        height: 48
                        size: Theme.fontMd
                        text: "Open"
                        onTapped: screen.app.customerOpenSale(modelData.saleId)
                    }
                }
            }
        }

        Label {
            x: 0
            y: 256
            width: 496
            visible: (screen.one.history || []).length === 0
            color: Theme.textMuted
            text: "No sales recorded for this customer yet."
        }

        Pager {
            x: 0
            y: 548
            visible: (screen.one.historyPages || 1) > 1
            buttonWidth: 120
            labelWidth: 240
            barHeight: 48
            prevText: "Newer"
            nextText: "Older"
            page: screen.one.historyPage || 0
            pages: screen.one.historyPages || 1
            onTurned: function(delta) { screen.app.customerHistoryTurn(delta) }
        }
    }

    Message {
        app: screen.app
        x: 520
        y: 658
        width: 496
        height: 34
        font.pixelSize: Theme.fontBodySm
        maximumLineCount: 1
    }

    Btn {
        objectName: "customerNewBtn"
        x: 520
        y: 696
        width: 204
        height: 64
        primary: true
        text: "New customer"
        onTapped: screen.app.customerNew()
    }
    Btn {
        objectName: "customerToggleActiveBtn"
        x: 840
        y: 696
        width: 176
        height: 64
        visible: screen.picked
        text: screen.one.active ? "Deactivate" : "Reactivate"
        onTapped: screen.app.customerToggleActive()
    }
}
