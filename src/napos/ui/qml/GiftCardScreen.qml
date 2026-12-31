pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: screen
    required property Controller app
    property var st: screen.app.status
    property var g: screen.app.giftCards.view || ({})
    property var sel: g.selected || ({})
    property var adj: g.adjust || ({})
    readonly property string backTarget: topBar.backText

    Header {
        id: topBar
        app: screen.app
        admin: true
        section: true
        title: "Gift cards & store credit"
        backText: "Admin"
        onBack: screen.app.go("admin_home")
    }

    // Left column: liability summary, search, and paged card list
    Item {
        x: 8
        y: 64
        width: 420
        height: 696

        Rectangle {
            width: 420
            height: 64
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle
            Label {
                x: 14
                y: 10
                font.pixelSize: Theme.fontXs
                font.bold: true
                color: Theme.textMuted
                text: "OUTSTANDING LIABILITY"
            }
            Label {
                x: 14
                y: 28
                font.pixelSize: Theme.fontH2
                font.bold: true
                color: Theme.primary
                text: screen.g.totalLiability || (screen.app.currency && screen.app.currency.zero) || ""
            }
            Label {
                anchors.right: parent.right
                anchors.rightMargin: 14
                anchors.verticalCenter: parent.verticalCenter
                font.pixelSize: Theme.fontMd
                color: Theme.textMuted
                text: (screen.g.cardCount || 0) + ((screen.g.cardCount || 0) === 1 ? " card" : " cards")
            }
        }

        Row {
            y: 72
            spacing: 8
            Btn {
                width: screen.g.query ? 316 : 420
                height: 48
                size: 16
                selected: !!(screen.g.query)
                text: screen.g.query ? "Search: " + screen.g.query : "Search by card code or clerk"
                onTapped: screen.app.giftCards.giftCardSearch()
            }
            Btn {
                visible: !!(screen.g.query)
                width: 96
                height: 48
                size: 16
                text: "Reset"
                onTapped: screen.app.giftCards.giftCardClearSearch()
            }
        }

        Label {
            x: 8
            y: 144
            width: 404
            wrapMode: Text.WordWrap
            color: Theme.textMuted
            visible: (screen.g.cards || []).length === 0
            text: screen.g.query ? "No matching gift cards or store credit." : "No gift cards or store credit issued yet."
        }

        Column {
            y: 128
            spacing: 6
            Repeater {
                model: screen.g.cards || []
                ListRow {
                    id: cardRow
                    required property var modelData
                    width: 420
                    height: 66  // seven of these and their gaps end above the pager
                    selected: !!cardRow.modelData.on
                    accessibleName: (cardRow.modelData.code || "")
                        + (cardRow.modelData.kind ? ", " + cardRow.modelData.kind : "")
                    onTapped: screen.app.giftCards.giftCardSelect(cardRow.modelData.code)
                    Label {
                        x: 14
                        y: 10
                        width: 260
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontBody
                        font.bold: true
                        text: cardRow.modelData.code
                    }
                    Label {
                        x: 14
                        y: 38
                        width: 260
                        elide: Text.ElideRight
                        font.pixelSize: Theme.fontSm
                        color: Theme.textMuted
                        text: cardRow.modelData.kind + "  \u00b7  " + cardRow.modelData.created
                    }
                    Label {
                        anchors.right: parent.right
                        anchors.rightMargin: 14
                        anchors.verticalCenter: parent.verticalCenter
                        font.pixelSize: Theme.fontHeading
                        font.bold: true
                        color: Theme.primary
                        text: cardRow.modelData.balance
                    }
                }
            }
        }

        Pager {
            y: 632
            barHeight: 64
            buttonWidth: 120
            labelWidth: 164
            visible: (screen.g.pages || 1) > 1
            page: screen.g.page || 0
            pages: screen.g.pages || 1
            onTurned: function(delta) { screen.app.giftCards.giftCardTurn(delta) }
        }
    }

    // Right column: empty state when no card is selected
    Rectangle {
        objectName: "giftCardEmptyState"
        x: 444
        y: 64
        width: 572
        height: 696
        radius: Theme.radiusMd
        color: Theme.surface
        border.color: Theme.borderSubtle
        visible: !(screen.sel && screen.sel.code)

        Column {
            anchors.centerIn: parent
            width: parent.width - 64
            spacing: 8

            Label {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontHeading
                font.bold: true
                color: Theme.textPrimary
                text: (screen.g.cards || []).length > 0
                    ? "Select a card"
                    : (screen.g.query ? "No matching cards" : "No gift cards or store credit yet")
            }
            Label {
                width: parent.width
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontMd
                color: Theme.textMuted
                text: (screen.g.cards || []).length > 0
                    ? "Choose a gift card or store credit on the left to view its balance, ledger history, or adjust its balance."
                    : (screen.g.query
                        ? "Try a different card code or clerk name, or tap Reset to show all cards."
                        : "Gift cards sold at the till and store credit issued for refunds will appear here.")
            }
        }
    }

    // Right column: selected card detail, ledger history, or adjustment panel
    Item {
        x: 444
        y: 64
        width: 572
        height: 696
        visible: !!(screen.sel && screen.sel.code)

        Rectangle {
            width: 572
            height: 112
            radius: Theme.radiusMd
            color: Theme.surface
            border.color: Theme.borderSubtle

            Label {
                objectName: "giftCardCodeLabel"
                fontSizeMode: Text.HorizontalFit
                minimumPixelSize: 10
                elide: Text.ElideNone
                x: 16
                y: 12
                width: Math.max(0, balanceLabel.x - x - 12)
                font.pixelSize: Theme.fontH2
                font.bold: true
                text: screen.sel.code || ""
            }
            Label {
                objectName: "giftCardMetaLabel"
                x: 16
                y: 44
                width: Math.max(0, (adjustBtn.visible ? Math.min(adjustBtn.x, balanceLabel.x) : balanceLabel.x) - x - 12)
                font.pixelSize: Theme.fontMd
                color: Theme.textMuted
                text: (screen.sel.kind || "") + "  \u00b7  Issued " + (screen.sel.created || "") + " by " + (screen.sel.clerk || "")
            }
            Label {
                objectName: "giftCardInitialLabel"
                x: 16
                y: 72
                width: adjustBtn.visible ? Math.max(0, adjustBtn.x - x - 12) : parent.width - 32
                font.pixelSize: Theme.fontMd
                color: Theme.textMuted
                text: "Initial value " + (screen.sel.initial || (screen.app.currency && screen.app.currency.zero) || "")
            }
            Label {
                id: balanceLabel
                objectName: "giftCardBalanceLabel"
                anchors.right: parent.right
                anchors.rightMargin: 16
                y: 12
                font.pixelSize: Theme.fontDisplaySm
                font.bold: true
                color: Theme.primary
                text: screen.sel.balance || (screen.app.currency && screen.app.currency.zero) || ""
            }
            Btn {
                id: adjustBtn
                objectName: "giftCardAdjustBtn"
                anchors.right: parent.right
                anchors.rightMargin: 16
                y: 56
                width: 172
                height: 48
                size: 16
                visible: !screen.adj.open
                text: "Adjust balance"
                onTapped: screen.app.giftCards.giftCardStartAdjust()
            }
        }

        // Ledger history view
        Item {
            y: 124
            width: 572
            height: 572
            visible: !screen.adj.open

            Label {
                font.pixelSize: Theme.fontBody
                font.bold: true
                color: Theme.textMuted
                text: "Activity history"
            }

            Column {
                y: 32
                spacing: 6
                Repeater {
                    model: screen.sel.entries || []
                    Rectangle {
                        id: entryRow
                        required property var modelData
                        width: 572
                        height: 64
                        radius: Theme.radiusMd
                        color: Theme.surface
                        border.color: Theme.borderSubtle

                        Label {
                            x: 14
                            y: 10
                            width: 380
                            elide: Text.ElideRight
                            font.pixelSize: Theme.fontBodySm
                            font.bold: true
                            text: entryRow.modelData.kind + "  \u00b7  " + entryRow.modelData.detail
                        }
                        Label {
                            x: 14
                            y: 36
                            width: 380
                            elide: Text.ElideRight
                            font.pixelSize: Theme.fontSm
                            color: Theme.textMuted
                            text: entryRow.modelData.when + "  \u00b7  " + entryRow.modelData.by
                        }
                        Label {
                            anchors.right: parent.right
                            anchors.rightMargin: 14
                            anchors.verticalCenter: parent.verticalCenter
                            font.pixelSize: Theme.fontHeading
                            font.bold: true
                            color: entryRow.modelData.positive ? Theme.primary : Theme.danger
                            text: entryRow.modelData.amount
                        }
                    }
                }
            }

            Pager {
                y: 468
                barHeight: 56
                buttonWidth: 140
                labelWidth: 276
                visible: (screen.sel.entryPages || 1) > 1
                page: screen.sel.entryPage || 0
                pages: screen.sel.entryPages || 1
                onTurned: function(delta) { screen.app.giftCards.giftCardHistoryTurn(delta) }
            }

            Label {
                y: 532
                width: 572
                wrapMode: Text.WordWrap
                font.bold: true
                color: screen.st.messageGood ? Theme.primary : Theme.danger
                text: screen.st.message || ""
            }
        }

        // Admin passcode-protected adjustment form
        Item {
            y: 124
            width: 572
            height: 572
            visible: !!screen.adj.open

            Label {
                objectName: "giftCardAdjustHeading"
                width: 572
                font.pixelSize: Theme.fontHeading
                font.bold: true
                text: "Adjust balance (admin approval required)"
            }

            Row {
                y: 36
                spacing: 8
                Btn {
                    width: 112; height: 48; size: 16
                    selected: screen.adj.sign === -1
                    text: "Deduct (\u2212)"
                    onTapped: screen.app.giftCards.giftCardAdjustSign(-1)
                }
                Btn {
                    width: 112; height: 48; size: 16
                    selected: screen.adj.sign === 1
                    text: "Add (+)"
                    onTapped: screen.app.giftCards.giftCardAdjustSign(1)
                }
            }

            Rectangle {
                objectName: "giftCardAdjustCard"
                y: 96
                width: 232
                height: 128
                radius: Theme.radiusMd
                color: Theme.surface
                border.color: Theme.borderSubtle
                clip: true
                Label {
                    x: 14
                    y: 12
                    width: parent.width - 28
                    font.pixelSize: Theme.fontXs
                    font.bold: true
                    color: Theme.textMuted
                    text: "ADJUSTMENT"
                }
                Label {
                    objectName: "giftCardAdjustAmount"
                    x: 14
                    y: 34
                    width: parent.width - 28
                    height: 44
                    verticalAlignment: Text.AlignVCenter
                    font.pixelSize: Theme.fontDisplaySm
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 14
                    font.bold: true
                    color: screen.adj.sign < 0 ? Theme.danger : Theme.primary
                    text: (screen.adj.sign < 0 ? "-" : "+") + (screen.adj.amount || (screen.app.currency && screen.app.currency.zero) || "")
                }
                Label {
                    objectName: "giftCardAdjustAfter"
                    x: 14
                    y: 90
                    width: parent.width - 28
                    font.pixelSize: Theme.fontMd
                    fontSizeMode: Text.HorizontalFit
                    minimumPixelSize: 12
                    color: Theme.textMuted
                    text: "New balance: " + (screen.adj.after || (screen.app.currency && screen.app.currency.zero) || "")
                }
            }

            Btn {
                y: 236
                width: 232
                height: 64
                size: 16
                selected: !!(screen.adj.reason)
                text: screen.adj.reason ? screen.adj.reason : "Type reason (required)"
                onTapped: screen.app.giftCards.giftCardAdjustReason()
            }

            Label {
                y: 312
                width: 232
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSm
                font.bold: true
                color: Theme.danger
                text: screen.adj.problem || screen.st.message || ""
            }

            Keypad { app: screen.app; x: 244; y: 36; allowDecimal: !!(screen.app.currency && screen.app.currency.allowDecimal) }

            Row {
                y: 500
                spacing: 8
                Btn { width: 140; height: 64; text: "Cancel"; onTapped: screen.app.giftCards.giftCardCancelAdjust() }
                Btn {
                    width: 424
                    height: 64
                    primary: true
                    size: 20
                    enabled: !!screen.adj.ready
                    reason: screen.adj.problem ? "Check amount" : "Enter amount and reason"
                    text: "Save adjustment"
                    onTapped: screen.app.giftCards.giftCardAdjustSave()
                }
            }
        }
    }
}
