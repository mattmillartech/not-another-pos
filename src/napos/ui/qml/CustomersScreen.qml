pragma ComponentBehavior: Bound
import QtQuick

// Customer directory: search, contact details, active status, and purchase history.
Item {
    id: screen
    required property Controller app
    property var c: screen.app.customers.view || ({})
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
            onTapped: screen.app.customers.customersSearch()
        }
        Btn {
            objectName: "customersActiveOnlyBtn"
            width: 196
            height: 52
            size: Theme.fontMd
            selected: !!(screen.c.activeOnly)
            text: screen.c.activeOnly ? "Active only" : "All customers"
            onTapped: screen.app.customers.customersToggleActiveOnly()
        }
        Btn {
            objectName: "customersClearBtn"
            width: 72
            height: 52
            size: Theme.fontMd
            enabled: !!(screen.c.filtered)
            text: "Clear"
            onTapped: screen.app.customers.customersClearFilters()
        }
    }

    Column {
        x: 8
        y: 124
        spacing: 8
        Repeater {
            model: screen.c.rows || []
            ListRow {
                id: delegateItem
                required property var modelData
                objectName: "customerRow_" + modelData.id
                width: 496
                height: 68
                selected: !!modelData.on
                accessibleName: (delegateItem.modelData.name || "")
                    + (delegateItem.modelData.detail ? ", " + delegateItem.modelData.detail : "")
                onTapped: screen.app.customers.customerPick(modelData.id)
                Label {
                    x: 16
                    anchors.verticalCenter: parent.verticalCenter
                    width: delegateItem.modelData.detail ? 276 : 464
                    font.pixelSize: Theme.fontBody
                    font.bold: true
                    elide: Text.ElideRight
                    color: delegateItem.modelData.active ? Theme.textPrimary : Theme.textMuted
                    text: delegateItem.modelData.name || ""
                }
                Label {
                    visible: !!delegateItem.modelData.detail
                    x: 300
                    anchors.verticalCenter: parent.verticalCenter
                    width: 180
                    horizontalAlignment: Text.AlignRight
                    font.pixelSize: Theme.fontBodySm
                    elide: Text.ElideRight
                    color: Theme.textMuted
                    text: delegateItem.modelData.detail || ""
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
        objectName: "customersPager"
        x: 8
        y: 704
        buttonWidth: 160
        labelWidth: 160
        barHeight: 56
        page: screen.c.page || 0
        pages: screen.c.pages || 1
        onTurned: function(delta) { screen.app.customers.customersTurn(delta) }
    }

    // ----- Right pane: empty state or selected customer profile and purchase history -----
    Rectangle {
        objectName: "customerEmptyState"
        x: 520
        y: 64
        width: 496
        height: 584
        visible: !screen.picked
        radius: Theme.radiusMd
        color: Theme.surface
        border.color: Theme.borderSubtle
        border.width: 1

        Column {
            anchors.centerIn: parent
            width: 360
            spacing: Theme.spaceSm
            Label {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                font.pixelSize: Theme.fontTitle
                font.bold: true
                color: Theme.textPrimary
                text: "Select a customer"
            }
            Label {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontBodySm
                color: Theme.textMuted
                text: "Choose a customer from the directory to view details and purchase history, or tap New customer to add one."
            }
        }
    }

    Item {
        x: 520
        y: 64
        width: 496
        height: 592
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
            onTapped: screen.app.customers.customerRename()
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
                onTapped: screen.app.customers.customerEditPhone()
            }
            Btn {
                objectName: "customerEmailBtn"
                width: 244
                height: 52
                size: Theme.fontMd
                text: screen.one.email ? "Email: " + screen.one.email : "Add email"
                onTapped: screen.app.customers.customerEditEmail()
            }
        }

        Row {
            x: 0
            y: 120
            spacing: 8
            Btn {
                objectName: "customerNoteBtn"
                width: 392
                height: 52
                size: Theme.fontMd
                text: screen.one.note ? "Note: " + screen.one.note : "Add note"
                onTapped: screen.app.customers.customerEditNote()
            }
            Rectangle {
                objectName: "customerStatusPill"
                width: 96
                height: 32
                y: 10
                radius: height / 2
                color: screen.one.active ? Theme.successSurface : Theme.surfaceMuted
                border.color: screen.one.active ? Theme.successBorder : Theme.borderSubtle
                border.width: 1
                Label {
                    objectName: "customerStatusLabel"
                    anchors.centerIn: parent
                    font.pixelSize: Theme.fontSm
                    font.bold: true
                    color: screen.one.active ? Theme.successText : Theme.textMuted
                    text: screen.one.active ? "Active" : "Inactive"
                }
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
                    id: delegateItem2
                    required property var modelData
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
                        text: delegateItem2.modelData.label || ""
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
                        text: delegateItem2.modelData.amount || ""
                    }
                    Btn {
                        objectName: "customerOpenSale_" + delegateItem2.modelData.saleId
                        x: 406
                        y: 10
                        width: 80
                        height: 48
                        size: Theme.fontMd
                        text: "Open"
                        onTapped: screen.app.customers.customerOpenSale(delegateItem2.modelData.saleId)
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
            objectName: "customerHistoryPager"
            x: 0
            y: 544
            visible: (screen.one.historyPages || 1) > 1
            buttonWidth: 120
            labelWidth: 240
            barHeight: 48
            prevText: "Newer"
            nextText: "Older"
            page: screen.one.historyPage || 0
            pages: screen.one.historyPages || 1
            onTurned: function(delta) { screen.app.customers.customerHistoryTurn(delta) }
        }
    }

    Message {
        objectName: "customersMessage"
        app: screen.app
        x: 520
        y: 656
        width: 496
        height: 44
        verticalAlignment: Text.AlignBottom
        font.pixelSize: Theme.fontBodySm
        maximumLineCount: 2
        elide: Text.ElideRight
    }

    Row {
        objectName: "customersFooterRow"
        x: 520
        y: 704
        spacing: 8
        Btn {
            objectName: "customerNewBtn"
            width: 244
            height: 56
            selected: true
            text: "New customer"
            onTapped: screen.app.customers.customerNew()
        }
        Btn {
            objectName: "customerToggleActiveBtn"
            width: 244
            height: 56
            visible: screen.picked
            text: screen.one.active ? "Deactivate" : "Reactivate"
            onTapped: screen.app.customers.customerToggleActive()
        }
    }
}
