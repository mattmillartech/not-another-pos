pragma Singleton
import QtQuick

QtObject {
    // Window, canvas, and surfaces
    readonly property color windowBg: "#20262c"
    readonly property color canvasBg: "#eef1f4"
    readonly property color surface: "#ffffff"
    readonly property color surfaceMuted: "#f4f6f8"
    readonly property color surfacePressed: "#d5dbe1"
    readonly property color surfaceDisabled: "#e4e4e4"
    readonly property color surfaceSelected: "#dce6ef"
    readonly property color surfaceSelectedPressed: "#c5d6e6"
    readonly property color surfaceRowAlt: "#e6eaee"

    // Brand and semantic accents
    readonly property color primary: "#14633f"
    readonly property color primaryPressed: "#0e472d"
    readonly property color selected: "#1f3b57"
    readonly property color selectedPressed: "#15283b"
    readonly property color adminHeader: "#6b2d0f"
    readonly property color danger: "#a3261b"
    readonly property color dangerPressed: "#871f16"
    readonly property color bannerHighlight: "#ffd76a"

    // Status and alert surfaces, borders, and text
    readonly property color dangerSurface: "#fdf0ee"
    readonly property color warningSurface: "#fff8eb"
    readonly property color warningBanner: "#fff3cd"
    readonly property color warningBorder: "#d9822b"
    readonly property color warningText: "#8a4b08"
    readonly property color successSurface: "#edf7ed"
    readonly property color successBorder: "#2e7d32"
    readonly property color successText: "#1f5c24"

    // Text colors
    readonly property color textPrimary: "#16202a"
    readonly property color textSecondary: "#374151"
    readonly property color textMuted: "#4a545e"
    readonly property color textSubtle: "#5b6670"
    readonly property color textDisabled: "#606060"
    readonly property color textOnDark: "#ffffff"
    readonly property color textOnSelectedMuted: "#cbd5e1"

    // Borders and dividers
    readonly property color border: "#8b949e"
    readonly property color borderSubtle: "#c3cad1"
    readonly property color divider: "#d8dee4"

    // Overlay scrims
    readonly property real scrimModalOpacity: 0.6
    readonly property real scrimBusyOpacity: 0.4
    readonly property color scrimModal: "#99000000"
    readonly property color scrimBusy: "#66000000"

    // Typography scale
    readonly property int fontXs: 12
    readonly property int fontSm: 14
    readonly property int fontBodySm: 15
    readonly property int fontMd: 16
    readonly property int fontBody: 18
    readonly property int fontLg: 20
    readonly property int fontTitle: 22
    readonly property int fontHeading: 24
    readonly property int fontH2: 28
    readonly property int fontH1: 32
    readonly property int fontDisplaySm: 36
    readonly property int fontDisplayMd: 40
    readonly property int fontDisplayLg: 48
    readonly property int fontDisplayXl: 56
    readonly property int fontHero: 64

    // Corner radii
    readonly property int radiusSm: 4
    readonly property int radiusMd: 8
    readonly property int radiusLg: 12

    // Spacing scale
    readonly property int spaceXs: 4
    readonly property int spaceSm: 8
    readonly property int spaceMd: 12
    readonly property int spaceLg: 16
    readonly property int spaceXl: 24
    readonly property int space2xl: 32
}
