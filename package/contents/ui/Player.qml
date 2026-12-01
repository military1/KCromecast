import "Locale.js" as L10n
import "TrackActions.js" as TrackActions
import QtQuick
import QtQuick.Controls as QQC
import QtQuick.Layouts
import QtQuick.Effects
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PC
import org.kde.plasma.plasmoid

Item {
    id: player
    required property var controller
    property bool choosingDevice: false
    property bool showHiddenDevices: false
    readonly property bool effectsActive: controller.expanded && !choosingDevice && !controller.reducedMotion
    readonly property var device: controller.device
    readonly property color ink: Kirigami.Theme.textColor
    readonly property color secondaryInk: Qt.rgba(ink.r, ink.g, ink.b, 0.6)
    readonly property string validTrackUrl: controller.active ? TrackActions.safeTrackUrl(device.track_url || "") : ""
    readonly property string trackProvider: TrackActions.trackProvider(validTrackUrl)
    readonly property var audioTracks: Array.isArray(device.tracks) ? device.tracks.filter(t => t && t.type === "AUDIO") : []
    readonly property var subtitleTracks: Array.isArray(device.tracks) ? device.tracks.filter(t => t && t.type === "TEXT") : []
    readonly property bool hasTracks: !!device.can_tracks && (audioTracks.length > 0 || subtitleTracks.length > 0)
    readonly property bool hasSecondaryControls: controller.active && (
        !!device.can_like || !!device.can_dislike || !!device.can_shuffle || !!device.can_repeat
        || !!device.can_playback_rate || hasTracks || !!device.can_queue || validTrackUrl.length > 0
    )
    readonly property bool showStatusLine: controller.errorText.length > 0 || !!controller.sleepActive
    readonly property var visibleDevices: showHiddenDevices ? controller.devices : controller.devices.filter(d => !d.hidden)
    readonly property int hiddenDeviceCount: controller.devices.filter(d => !!d.hidden).length
    readonly property bool modalDialogOpen: spotifySetup.opened || youtubeSetup.opened || queueView.opened || diagnosticsDialog.opened || sleepDialog.opened

    implicitWidth: 352
    implicitHeight: 392 + (hasSecondaryControls ? 36 : 0) + (showStatusLine ? 28 : 0)
    Layout.minimumWidth: 332
    Layout.minimumHeight: implicitHeight
    Layout.preferredWidth: 352
    Layout.preferredHeight: implicitHeight
    focus: true

    function triggerRate(target) {
        if (!controller.active) return;
        if (target === "like" && !device.can_like) return;
        if (target === "dislike" && !device.can_dislike) return;
        if (device.rating_needs_auth) {
            youtubeSetup.open();
            return;
        }
        controller.send("rate", device.rating === target ? "none" : target);
    }

    function nextRepeatMode() {
        if (!device.repeat || device.repeat === "off") return "context";
        if (device.repeat === "context") return "track";
        return "off";
    }

    function formatRate(rate) {
        var value = Number(rate);
        if (!(value > 0)) value = 1;
        return (Math.round(value * 100) / 100) + "x";
    }

    function isTrackActive(trackId) {
        return Array.isArray(device.active_tracks) && device.active_tracks.indexOf(trackId) !== -1;
    }

    function activeAudioId() {
        for (let i = 0; i < audioTracks.length; i++) {
            if (isTrackActive(audioTracks[i].id)) return audioTracks[i].id;
        }
        return null;
    }

    function activeSubtitleId() {
        for (let i = 0; i < subtitleTracks.length; i++) {
            if (isTrackActive(subtitleTracks[i].id)) return subtitleTracks[i].id;
        }
        return null;
    }

    function trackDisplayName(track) {
        if (!track) return "";
        var name = String(track.name || "").trim();
        var lang = String(track.language || "").trim();
        if (name && lang && name.toLowerCase().indexOf(lang.toLowerCase()) === -1) return name + " (" + lang + ")";
        if (name) return name;
        if (lang) return lang;
        return L10n.tr(Qt.locale(), "Track %1", track.id);
    }

    function openTrackLabel() {
        if (trackProvider === "youtube_music") return L10n.tr(Qt.locale(), "Open in YouTube Music");
        if (trackProvider === "youtube") return L10n.tr(Qt.locale(), "Open in YouTube");
        if (trackProvider === "spotify") return L10n.tr(Qt.locale(), "Open in Spotify");
        return L10n.tr(Qt.locale(), "Open track");
    }

    Keys.onPressed: function(event) {
        if (modalDialogOpen) return;
        if (event.key === Qt.Key_Escape) {
            choosingDevice = false;
            event.accepted = true;
            return;
        }
        if (choosingDevice) return;
        var shift = (event.modifiers & Qt.ShiftModifier) !== 0;
        if (event.key === Qt.Key_Space && controller.active) {
            controller.send("toggle");
            event.accepted = true;
        } else if (event.key === Qt.Key_Left && shift && controller.active && device.can_seek && !controller.busy) {
            controller.send("seek_delta", -10);
            event.accepted = true;
        } else if (event.key === Qt.Key_Right && shift && controller.active && device.can_seek && !controller.busy) {
            controller.send("seek_delta", 10);
            event.accepted = true;
        } else if (event.key === Qt.Key_Left && !shift && controller.active && device.can_previous && !controller.busy) {
            controller.send("previous");
            event.accepted = true;
        } else if (event.key === Qt.Key_Right && !shift && controller.active && device.can_next && !controller.busy) {
            controller.send("next");
            event.accepted = true;
        } else if (event.key === Qt.Key_Up && controller.available && device.can_volume !== false) {
            controller.send("volume_delta", 5);
            event.accepted = true;
        } else if (event.key === Qt.Key_Down && controller.available && device.can_volume !== false) {
            controller.send("volume_delta", -5);
            event.accepted = true;
        } else if (event.key === Qt.Key_M && controller.available && device.transport !== "spotify") {
            controller.send("mute");
            event.accepted = true;
        } else if (event.key === Qt.Key_L && controller.active && device.can_like) {
            player.triggerRate("like");
            event.accepted = true;
        } else if (event.key === Qt.Key_D && controller.active && device.can_dislike) {
            player.triggerRate("dislike");
            event.accepted = true;
        }
    }

    component ActionPill: QQC.AbstractButton {
        id: pill
        property string glyph: ""
        property string label: ""
        property string hint: text
        property bool active: false
        property bool negative: false
        property int pillHeight: 28
        property int iconSize: 16
        readonly property color accentColor: negative ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.highlightColor

        implicitWidth: label.length > 0 ? Math.max(pillHeight, pillContent.implicitWidth + 14) : pillHeight
        implicitHeight: pillHeight
        hoverEnabled: true
        focusPolicy: Qt.StrongFocus
        opacity: enabled ? 1 : 0.3
        scale: down ? 0.93 : 1
        Accessible.name: hint
        Accessible.role: Accessible.Button

        Behavior on scale { NumberAnimation { duration: player.controller.reducedMotion ? 0 : 100 } }
        Behavior on opacity { NumberAnimation { duration: player.controller.reducedMotion ? 0 : 120 } }

        background: Rectangle {
            radius: height / 2
            color: pill.active
                ? Qt.rgba(pill.accentColor.r, pill.accentColor.g, pill.accentColor.b, pill.hovered ? 0.28 : 0.2)
                : Qt.rgba(1, 1, 1, pill.down ? 0.18 : pill.hovered ? 0.12 : 0.045)
            border.width: pill.activeFocus || pill.active ? 1 : 0
            border.color: pill.activeFocus
                ? Kirigami.Theme.highlightColor
                : Qt.rgba(pill.accentColor.r, pill.accentColor.g, pill.accentColor.b, 0.55)
        }
        contentItem: Item {
            id: pillContent
            implicitWidth: pill.label.length > 0 ? pillLabel.implicitWidth : pill.iconSize
            implicitHeight: pill.label.length > 0 ? pillLabel.implicitHeight : pill.iconSize
            Kirigami.Icon {
                anchors.centerIn: parent
                visible: pill.glyph.length > 0 && pill.label.length === 0
                source: pill.glyph
                width: pill.iconSize
                height: pill.iconSize
                color: pill.active ? pill.accentColor : player.ink
            }
            PC.Label {
                id: pillLabel
                anchors.centerIn: parent
                visible: pill.label.length > 0
                text: pill.label
                font.pixelSize: 10
                font.weight: pill.active ? Font.DemiBold : Font.Medium
                color: pill.active ? pill.accentColor : player.ink
            }
        }
        QQC.ToolTip.visible: hovered && hint.length > 0
        QQC.ToolTip.text: hint
        QQC.ToolTip.delay: 650
    }

    Rectangle {
        anchors.fill: parent
        anchors.margins: 4
        radius: 18
        color: Qt.rgba(Kirigami.Theme.backgroundColor.r, Kirigami.Theme.backgroundColor.g,
                       Kirigami.Theme.backgroundColor.b,
                       (typeof Plasmoid !== "undefined" && Plasmoid && Plasmoid.configuration && Plasmoid.configuration.glassOpacity !== undefined)
                       ? Plasmoid.configuration.glassOpacity : 0.78)
        border.color: Qt.rgba(1, 1, 1, 0.12)
        border.width: 1
    }
    Image {
        id: glowSource
        anchors.top: parent.top
        anchors.horizontalCenter: parent.horizontalCenter
        width: parent.width * 0.6
        height: width
        source: player.effectsActive ? device.artwork || "" : ""
        sourceSize: Qt.size(96, 96)
        fillMode: Image.PreserveAspectCrop
        visible: false
        asynchronous: true
    }
    MultiEffect {
        anchors.fill: glowSource
        source: glowSource
        blurEnabled: true
        blurMax: 64
        blur: 1
        saturation: 0.15
        opacity: 0.13
        visible: player.effectsActive && glowSource.status === Image.Ready
    }
    Rectangle {
        anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
        anchors.margins: 5
        height: parent.height * 0.26
        radius: 17
        gradient: Gradient {
            GradientStop { position: 0; color: Qt.rgba(1, 1, 1, 0.065) }
            GradientStop { position: 1; color: "transparent" }
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 8
        visible: !player.choosingDevice

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            Image { source: Qt.resolvedUrl("../icons/kcromecast.svg"); Layout.preferredWidth: 20; Layout.preferredHeight: 20 }
            PC.Label {
                text: "KCromecast"
                font.weight: Font.DemiBold
                font.pixelSize: 13
                Layout.fillWidth: true
            }
            GlassButton {
                glyph: "view-refresh"
                hint: L10n.tr(Qt.locale(), "Refresh")
                quiet: true
                implicitWidth: 28
                onClicked: controller.refresh()
                visible: !controller.online
            }
            GlassButton {
                id: moreButton
                glyph: "view-more-symbolic"
                hint: L10n.tr(Qt.locale(), "More controls")
                quiet: true
                implicitWidth: 28
                onClicked: moreMenu.popup()
            }
        }

        QQC.AbstractButton {
            id: outputButton
            Layout.fillWidth: true
            implicitHeight: 42
            hoverEnabled: true
            onClicked: player.choosingDevice = true
            Accessible.name: L10n.tr(Qt.locale(), "Choose speakers")
            background: Rectangle {
                radius: 12
                color: Qt.rgba(1, 1, 1, outputButton.hovered ? 0.1 : 0.045)
                border.color: Qt.rgba(1, 1, 1, 0.09)
            }
            contentItem: RowLayout {
                spacing: 10
                Kirigami.Icon { source: device.group ? "audio-speakers-symbolic" : "network-wireless-symbolic"; Layout.preferredWidth: 18; Layout.preferredHeight: 18 }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 1
                    PC.Label { text: device.name || L10n.tr(Qt.locale(), "Choose speakers"); font.pixelSize: 12; font.weight: Font.DemiBold; Layout.fillWidth: true; elide: Text.ElideRight }
                    RowLayout {
                        spacing: 4
                        Image {
                            visible: device.service === "spotify"
                            source: Qt.resolvedUrl("../icons/spotify.svg")
                            Layout.preferredWidth: 10; Layout.preferredHeight: 10
                        }
                        PC.Label { text: controller.available ? (device.app || L10n.tr(Qt.locale(), "Ready to play"))
                            : controller.online ? (device.connection === "CONNECTING" ? L10n.tr(Qt.locale(), "Reconnecting…") : L10n.tr(Qt.locale(), "Speakers unavailable"))
                            : controller.hadConnection ? L10n.tr(Qt.locale(), "Reconnecting…") : L10n.tr(Qt.locale(), "Connecting…"); color: player.secondaryInk; font.pixelSize: 10 }
                    }
                }
                Rectangle { width: 6; height: 6; radius: 3; color: controller.available ? "#78d9b0" : player.secondaryInk }
                Kirigami.Icon { source: "arrow-down"; Layout.preferredWidth: 14; Layout.preferredHeight: 14; color: player.secondaryInk }
            }
            leftPadding: 14
            rightPadding: 14
        }

        RowLayout {
            Layout.fillWidth: true
            Layout.preferredHeight: 88
            spacing: 14
            Artwork {
                Layout.preferredWidth: 88
                Layout.preferredHeight: 88
                cornerRadius: 15
                source: controller.expanded && controller.active ? device.artwork || "" : ""
                scale: controller.active && device.state === "PAUSED" && !controller.reducedMotion ? 0.96 : 1
                Behavior on scale { NumberAnimation { duration: controller.reducedMotion ? 0 : 180; easing.type: Easing.OutCubic } }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 5
                SelectableText {
                    Layout.fillWidth: true
                    trackTitle: controller.active ? device.title || "" : ""
                    trackArtist: device.artist || ""
                    trackUrl: player.validTrackUrl
                    text: controller.active ? device.title || L10n.tr(Qt.locale(), "Playing on your speakers")
                        : !controller.online ? L10n.tr(Qt.locale(), "Connecting to your music") : L10n.tr(Qt.locale(), "Start with your phone")
                    font.pixelSize: 16
                    font.weight: Font.DemiBold
                    maximumLines: 2
                }
                SelectableText {
                    Layout.fillWidth: true
                    trackTitle: controller.active ? device.title || "" : ""
                    trackArtist: device.artist || ""
                    trackUrl: player.validTrackUrl
                    text: controller.active ? device.artist || device.app || ""
                        : L10n.tr(Qt.locale(), "Cast music to these speakers, then control it here.")
                    color: player.secondaryInk
                    font.pixelSize: 11
                    maximumLines: controller.active ? 1 : 2
                }
                SelectableText {
                    Layout.fillWidth: true
                    trackTitle: controller.active ? device.title || "" : ""
                    trackArtist: device.artist || ""
                    trackUrl: player.validTrackUrl
                    visible: controller.active && !!device.album && device.album !== device.title
                    text: device.album || ""
                    font.pixelSize: 10
                    color: player.secondaryInk
                }
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            spacing: -4
            QQC.Slider {
                id: seek
                Layout.fillWidth: true
                from: 0
                to: Math.max(1, device.duration || 0)
                property real pendingValue: 0
                enabled: controller.active && !!device.can_seek && !controller.busy
                onMoved: { pendingValue = value; if (!pressed) seekCommit.restart(); }
                onPressedChanged: {
                    if (pressed) pendingValue = value;
                    else if (enabled) { seekCommit.stop(); controller.send("seek", pendingValue); }
                }
                Accessible.name: L10n.tr(Qt.locale(), "Playback position")
                Binding { target: seek; property: "value"; when: !seek.pressed && !seekCommit.running; value: Math.min(seek.to, controller.playbackPosition) }
                Timer { id: seekCommit; interval: 350; onTriggered: if (!seek.pressed) controller.send("seek", seek.pendingValue) }
            }
            RowLayout {
                Layout.fillWidth: true
                PC.Label { text: controller.formatTime(seek.pressed ? seek.value : controller.playbackPosition); color: player.secondaryInk; font.pixelSize: 10; font.family: "monospace" }
                Item { Layout.fillWidth: true }
                PC.Label { text: device.duration ? controller.formatTime(device.duration) : "—:—"; color: player.secondaryInk; font.pixelSize: 10; font.family: "monospace" }
            }
        }

        RowLayout {
            Layout.alignment: Qt.AlignHCenter
            spacing: controller.active && !!device.can_seek ? 10 : 20
            GlassButton {
                glyph: "media-skip-backward"
                hint: L10n.tr(Qt.locale(), "Previous track")
                quiet: true
                enabled: controller.active && !!device.can_previous && !controller.busy
                onClicked: controller.send("previous")
            }
            ActionPill {
                visible: controller.active && !!device.can_seek
                label: "-10s"
                hint: L10n.tr(Qt.locale(), "Back 10 seconds")
                enabled: !controller.busy
                onClicked: controller.send("seek_delta", -10)
            }
            GlassButton {
                prominent: true
                implicitWidth: 52
                padding: 14
                glyph: controller.playing ? "media-playback-pause" : "media-playback-start"
                hint: controller.playing ? L10n.tr(Qt.locale(), "Pause") : L10n.tr(Qt.locale(), "Play")
                enabled: controller.available && (device.state === "PAUSED" || !!device.can_pause) && (controller.active || device.transport === "spotify") && !controller.busy
                onClicked: controller.send("toggle")
            }
            ActionPill {
                visible: controller.active && !!device.can_seek
                label: "+10s"
                hint: L10n.tr(Qt.locale(), "Forward 10 seconds")
                enabled: !controller.busy
                onClicked: controller.send("seek_delta", 10)
            }
            GlassButton {
                glyph: "media-skip-forward"
                hint: L10n.tr(Qt.locale(), "Next track")
                quiet: true
                enabled: controller.active && !!device.can_next && !controller.busy
                onClicked: controller.send("next")
            }
        }

        RowLayout {
            Layout.alignment: Qt.AlignHCenter
            spacing: 6
            visible: player.hasSecondaryControls

            ActionPill {
                visible: !!device.can_like
                glyph: "love"
                active: device.rating === "like"
                hint: device.rating_needs_auth ? L10n.tr(Qt.locale(), "Connect YouTube to rate tracks")
                    : device.rating === "like" ? L10n.tr(Qt.locale(), "Remove like")
                    : L10n.tr(Qt.locale(), "Like")
                enabled: !controller.busy
                onClicked: player.triggerRate("like")
            }
            ActionPill {
                visible: !!device.can_dislike
                glyph: "dialog-cancel"
                active: device.rating === "dislike"
                negative: true
                hint: device.rating_needs_auth ? L10n.tr(Qt.locale(), "Connect YouTube to rate tracks")
                    : device.rating === "dislike" ? L10n.tr(Qt.locale(), "Remove dislike")
                    : L10n.tr(Qt.locale(), "Dislike")
                enabled: !controller.busy
                onClicked: player.triggerRate("dislike")
            }
            ActionPill {
                visible: !!device.can_shuffle
                glyph: "media-playlist-shuffle"
                active: !!device.shuffle
                hint: device.shuffle ? L10n.tr(Qt.locale(), "Disable shuffle") : L10n.tr(Qt.locale(), "Shuffle")
                enabled: !controller.busy
                onClicked: controller.send("shuffle", !device.shuffle)
            }
            ActionPill {
                visible: !!device.can_repeat
                glyph: device.repeat === "track" ? "media-playlist-repeat-song" : "media-playlist-repeat"
                active: device.repeat === "context" || device.repeat === "track"
                hint: device.repeat === "track" ? L10n.tr(Qt.locale(), "Repeat one")
                    : device.repeat === "context" ? L10n.tr(Qt.locale(), "Repeat all")
                    : L10n.tr(Qt.locale(), "Repeat off")
                enabled: !controller.busy
                onClicked: controller.send("repeat", player.nextRepeatMode())
            }
            ActionPill {
                id: speedButton
                visible: !!device.can_playback_rate
                label: player.formatRate(device.playback_rate)
                active: Math.abs((Number(device.playback_rate) || 1) - 1) > 0.05
                hint: L10n.tr(Qt.locale(), "Playback speed")
                enabled: !controller.busy
                onClicked: speedMenu.popup()
            }
            ActionPill {
                id: tracksButton
                visible: player.hasTracks
                glyph: "media-view-subtitles-symbolic"
                active: player.activeSubtitleId() !== null
                hint: L10n.tr(Qt.locale(), "Audio and subtitles")
                enabled: !controller.busy
                onClicked: tracksMenu.popup()
            }
            ActionPill {
                visible: !!device.can_queue
                glyph: "view-media-playlist"
                hint: L10n.tr(Qt.locale(), "Up next")
                onClicked: queueView.open()
            }
            ActionPill {
                visible: player.validTrackUrl.length > 0
                glyph: "open-link-symbolic"
                hint: player.openTrackLabel()
                onClicked: Qt.openUrlExternally(player.validTrackUrl)
            }
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            GlassButton {
                implicitWidth: 28
                quiet: true
                glyph: device.muted ? "audio-volume-muted" : device.volume > 65 ? "audio-volume-high" : "audio-volume-low"
                hint: device.muted ? L10n.tr(Qt.locale(), "Unmute") : L10n.tr(Qt.locale(), "Mute")
                enabled: controller.available && device.transport !== "spotify"
                onClicked: controller.send("mute")
            }
            QQC.Slider {
                id: volume
                Layout.fillWidth: true
                from: 0; to: 100
                property real pendingValue: 0
                enabled: controller.available && device.can_volume !== false
                Accessible.name: L10n.tr(Qt.locale(), "Volume")
                onMoved: { pendingValue = value; if (!pressed) volumeCommit.restart(); }
                onPressedChanged: {
                    if (pressed) pendingValue = value;
                    else if (enabled) { volumeCommit.stop(); controller.send("volume", Math.round(pendingValue)); }
                }
                Keys.onLeftPressed: { value = Math.max(0, value - 1); pendingValue = value; volumeCommit.restart(); }
                Keys.onRightPressed: { value = Math.min(100, value + 1); pendingValue = value; volumeCommit.restart(); }
                Binding { target: volume; property: "value"; when: !volume.pressed && !volumeCommit.running; value: player.device.volume || 0 }
                Timer { id: volumeCommit; interval: 180; onTriggered: controller.send("volume", Math.round(volume.pendingValue)) }
            }
            PC.Label {
                Layout.preferredWidth: 30
                horizontalAlignment: Text.AlignRight
                text: Math.round(volume.pressed ? volume.value : device.volume || 0) + "%"
                font.pixelSize: 11
                color: player.secondaryInk
            }
        }

        PC.Label {
            Layout.fillWidth: true
            visible: player.showStatusLine
            text: controller.errorText
                || (controller.sleepEndOfTrack
                    ? L10n.tr(Qt.locale(), "Sleep at end of track")
                    : L10n.tr(Qt.locale(), "Sleep in %1", controller.formatTime(controller.sleepRemaining)))
            color: controller.errorText ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.highlightColor
            font.pixelSize: 10
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignHCenter
        }
        PC.Label {
            Layout.fillWidth: true
            text: L10n.tr(Qt.locale(), "Middle-click: pause · Scroll: volume")
            color: player.secondaryInk
            font.pixelSize: 10
            wrapMode: Text.WordWrap
            horizontalAlignment: Text.AlignHCenter
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 16
        spacing: 10
        visible: player.choosingDevice
        RowLayout {
            GlassButton { glyph: "go-previous"; hint: L10n.tr(Qt.locale(), "Back"); quiet: true; onClicked: player.choosingDevice = false }
            PC.Label { text: L10n.tr(Qt.locale(), "Your speakers"); font.pixelSize: 16; font.weight: Font.DemiBold; Layout.fillWidth: true }
            GlassButton { glyph: "view-refresh"; hint: L10n.tr(Qt.locale(), "Refresh"); quiet: true; onClicked: controller.refresh() }
        }
        PC.Label { text: L10n.tr(Qt.locale(), "Choose where to control playback"); color: player.secondaryInk; Layout.fillWidth: true; wrapMode: Text.WordWrap }
        QQC.ScrollView {
            Layout.fillWidth: true
            Layout.fillHeight: true
            contentWidth: availableWidth
            ColumnLayout {
                width: parent.width
                spacing: 8
                Repeater {
                    model: player.visibleDevices
                    delegate: Rectangle {
                        id: deviceCard
                        required property var modelData
                        readonly property bool selected: modelData.id === controller.selectedId
                        Layout.fillWidth: true
                        implicitHeight: 68
                        radius: 14
                        opacity: modelData.hidden ? 0.58 : 1.0
                        color: selected ? Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g, Kirigami.Theme.highlightColor.b, 0.12)
                            : Qt.rgba(1, 1, 1, selectBtn.hovered ? 0.09 : 0.04)
                        border.color: selected ? Qt.rgba(Kirigami.Theme.highlightColor.r, Kirigami.Theme.highlightColor.g, Kirigami.Theme.highlightColor.b, 0.55) : Qt.rgba(1, 1, 1, 0.09)

                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 12
                            anchors.rightMargin: 8
                            spacing: 6

                            QQC.AbstractButton {
                                id: selectBtn
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                hoverEnabled: true
                                Accessible.name: deviceCard.modelData.name
                                onClicked: { controller.selectDevice(deviceCard.modelData.id); player.choosingDevice = false; }
                                background: null
                                contentItem: RowLayout {
                                    spacing: 10
                                    Kirigami.Icon {
                                        source: deviceCard.modelData.group ? "audio-speakers-symbolic" : "audio-speakers"
                                        Layout.preferredWidth: 22
                                        Layout.preferredHeight: 22
                                        color: deviceCard.selected ? Kirigami.Theme.highlightColor : player.ink
                                    }
                                    ColumnLayout {
                                        Layout.fillWidth: true
                                        spacing: 4
                                        PC.Label {
                                            text: deviceCard.modelData.name
                                            font.weight: Font.DemiBold
                                            elide: Text.ElideRight
                                            Layout.fillWidth: true
                                        }
                                        PC.Label {
                                            text: !deviceCard.modelData.connected ? L10n.tr(Qt.locale(), "Offline")
                                                : deviceCard.modelData.state === "IDLE" ? L10n.tr(Qt.locale(), "Ready to play")
                                                : deviceCard.modelData.title || deviceCard.modelData.app
                                            color: player.secondaryInk
                                            font.pixelSize: 11
                                            elide: Text.ElideRight
                                            Layout.fillWidth: true
                                        }
                                    }
                                    Kirigami.Icon {
                                        source: "checkmark"
                                        visible: deviceCard.selected
                                        Layout.preferredWidth: 16
                                        Layout.preferredHeight: 16
                                        color: Kirigami.Theme.highlightColor
                                    }
                                }
                            }

                            ActionPill {
                                glyph: "pin"
                                pillHeight: 26
                                iconSize: 14
                                active: !!deviceCard.modelData.pinned
                                hint: deviceCard.modelData.pinned ? L10n.tr(Qt.locale(), "Unpin speaker") : L10n.tr(Qt.locale(), "Pin speaker")
                                onClicked: controller.updatePreferences(deviceCard.modelData.pinned ? {unpin: deviceCard.modelData.id} : {pin: deviceCard.modelData.id})
                            }
                            ActionPill {
                                glyph: deviceCard.modelData.hidden ? "view-visible" : "view-hidden"
                                pillHeight: 26
                                iconSize: 14
                                hint: deviceCard.modelData.hidden ? L10n.tr(Qt.locale(), "Show speaker") : L10n.tr(Qt.locale(), "Hide speaker")
                                onClicked: controller.updatePreferences(deviceCard.modelData.hidden ? {unhide: deviceCard.modelData.id} : {hide: deviceCard.modelData.id})
                            }
                        }
                    }
                }
                PC.Label {
                    visible: !player.visibleDevices.length
                    text: player.hiddenDeviceCount > 0
                        ? L10n.tr(Qt.locale(), "All speakers are hidden.")
                        : L10n.tr(Qt.locale(), "Looking for Chromecast speakers on your network…")
                    wrapMode: Text.WordWrap
                    Layout.fillWidth: true
                    color: player.secondaryInk
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            visible: player.hiddenDeviceCount > 0 || player.showHiddenDevices
            QQC.CheckBox {
                text: L10n.tr(Qt.locale(), "Show hidden speakers (%1)", player.hiddenDeviceCount)
                checked: player.showHiddenDevices
                onToggled: player.showHiddenDevices = checked
                font.pixelSize: 11
            }
        }
        RowLayout {
            Layout.fillWidth: true
            spacing: 8
            PC.Label {
                text: L10n.tr(Qt.locale(), "Follow active speaker")
                Layout.fillWidth: true
                font.pixelSize: 12
                elide: Text.ElideRight
            }
            QQC.Switch {
                checked: !!(controller.preferences && controller.preferences.follow_active)
                Accessible.name: L10n.tr(Qt.locale(), "Follow active speaker")
                onToggled: controller.updatePreferences({follow_active: checked})
            }
        }
        PC.Label { text: L10n.tr(Qt.locale(), "Speaker groups are managed in Google Home."); color: player.secondaryInk; font.pixelSize: 11; Layout.fillWidth: true; wrapMode: Text.WordWrap }
    }

    QQC.Menu {
        id: speedMenu
        parent: speedButton
        y: speedButton.height
        QQC.MenuItem { text: "0.75x"; checkable: true; checked: Math.abs((Number(device.playback_rate) || 1) - 0.75) < 0.05; onTriggered: controller.send("playback_rate", 0.75) }
        QQC.MenuItem { text: "1x"; checkable: true; checked: Math.abs((Number(device.playback_rate) || 1) - 1.0) < 0.05; onTriggered: controller.send("playback_rate", 1.0) }
        QQC.MenuItem { text: "1.25x"; checkable: true; checked: Math.abs((Number(device.playback_rate) || 1) - 1.25) < 0.05; onTriggered: controller.send("playback_rate", 1.25) }
        QQC.MenuItem { text: "1.5x"; checkable: true; checked: Math.abs((Number(device.playback_rate) || 1) - 1.5) < 0.05; onTriggered: controller.send("playback_rate", 1.5) }
        QQC.MenuItem { text: "2x"; checkable: true; checked: Math.abs((Number(device.playback_rate) || 1) - 2.0) < 0.05; onTriggered: controller.send("playback_rate", 2.0) }
    }

    QQC.Menu {
        id: tracksMenu
        parent: tracksButton
        y: tracksButton.height

        QQC.Menu {
            id: audioSubMenu
            title: L10n.tr(Qt.locale(), "Audio track")
            enabled: player.audioTracks.length > 0
            Instantiator {
                model: player.audioTracks
                delegate: QQC.MenuItem {
                    required property var modelData
                    text: player.trackDisplayName(modelData)
                    checkable: true
                    checked: player.isTrackActive(modelData.id)
                    onTriggered: controller.send("tracks", {audio: modelData.id, subtitle: player.activeSubtitleId()})
                }
                onObjectAdded: function(index, object) { audioSubMenu.insertItem(index, object); }
                onObjectRemoved: function(index, object) { audioSubMenu.removeItem(object); }
            }
        }
        QQC.Menu {
            id: subtitleSubMenu
            title: L10n.tr(Qt.locale(), "Subtitles")
            enabled: player.subtitleTracks.length > 0
            QQC.MenuItem {
                text: L10n.tr(Qt.locale(), "Off")
                checkable: true
                checked: player.activeSubtitleId() === null
                onTriggered: controller.send("tracks", {audio: player.activeAudioId(), subtitle: null})
            }
            QQC.MenuSeparator {}
            Instantiator {
                model: player.subtitleTracks
                delegate: QQC.MenuItem {
                    required property var modelData
                    text: player.trackDisplayName(modelData)
                    checkable: true
                    checked: player.isTrackActive(modelData.id)
                    onTriggered: controller.send("tracks", {audio: player.activeAudioId(), subtitle: modelData.id})
                }
                onObjectAdded: function(index, object) { subtitleSubMenu.insertItem(index + 2, object); }
                onObjectRemoved: function(index, object) { subtitleSubMenu.removeItem(object); }
            }
        }
    }

    QQC.Menu {
        id: moreMenu
        parent: moreButton
        y: moreButton.height
        QQC.Menu {
            title: L10n.tr(Qt.locale(), "Sleep timer")
            enabled: controller.available || !!controller.sleepActive
            QQC.MenuItem { text: L10n.tr(Qt.locale(), "15 minutes"); onTriggered: controller.send("sleep", 15) }
            QQC.MenuItem { text: L10n.tr(Qt.locale(), "30 minutes"); onTriggered: controller.send("sleep", 30) }
            QQC.MenuItem { text: L10n.tr(Qt.locale(), "45 minutes"); onTriggered: controller.send("sleep", 45) }
            QQC.MenuItem { text: L10n.tr(Qt.locale(), "1 hour"); onTriggered: controller.send("sleep", 60) }
            QQC.MenuItem {
                text: L10n.tr(Qt.locale(), "End of track")
                enabled: controller.active
                onTriggered: controller.send("sleep", {mode: "end_of_track", fade_seconds: 0})
            }
            QQC.MenuItem { text: L10n.tr(Qt.locale(), "Custom timer…"); enabled: controller.available; onTriggered: sleepDialog.open() }
            QQC.MenuSeparator {}
            QQC.MenuItem { text: L10n.tr(Qt.locale(), "Cancel timer"); enabled: !!controller.sleepActive; onTriggered: controller.send("sleep", 0) }
        }
        QQC.MenuSeparator {}
        QQC.MenuItem { text: "YouTube Music…"; icon.name: "media-playback-start"; onTriggered: youtubeSetup.open() }
        QQC.MenuItem { text: "Spotify Connect…"; icon.name: Qt.resolvedUrl("../icons/spotify.svg"); onTriggered: spotifySetup.open() }
        QQC.MenuSeparator {}
        QQC.MenuItem {
            text: L10n.tr(Qt.locale(), "Recover playback")
            icon.name: "media-playback-start"
            enabled: !!controller.selectedId && !controller.busy
            onTriggered: controller.send("recover")
        }
        QQC.MenuItem { text: L10n.tr(Qt.locale(), "Reconnect speakers"); icon.name: "view-refresh"; onTriggered: controller.refresh() }
        QQC.MenuItem {
            text: L10n.tr(Qt.locale(), "Device info…")
            icon.name: "documentinfo"
            enabled: !!controller.selectedId
            onTriggered: diagnosticsDialog.open()
        }
        QQC.MenuSeparator {}
        QQC.MenuItem { text: L10n.tr(Qt.locale(), "Stop casting"); icon.name: "media-playback-stop"; enabled: controller.active; onTriggered: controller.send("stop") }
    }

    SpotifySetup { id: spotifySetup; parent: QQC.Overlay.overlay; controller: player.controller }
    YouTubeSetup { id: youtubeSetup; parent: QQC.Overlay.overlay; controller: player.controller }
    QueueView { id: queueView; parent: QQC.Overlay.overlay; controller: player.controller }
    DiagnosticsDialog { id: diagnosticsDialog; parent: QQC.Overlay.overlay; controller: player.controller }

    QQC.Dialog {
        id: sleepDialog
        parent: QQC.Overlay.overlay
        anchors.centerIn: parent
        width: 302
        modal: true
        title: L10n.tr(Qt.locale(), "Sleep timer")
        onOpened: if (!controller.active) endOfTrack.checked = false
        footer: QQC.DialogButtonBox {
            QQC.Button { text: L10n.tr(Qt.locale(), "Start timer"); QQC.DialogButtonBox.buttonRole: QQC.DialogButtonBox.AcceptRole }
            QQC.Button { text: L10n.tr(Qt.locale(), "Cancel"); QQC.DialogButtonBox.buttonRole: QQC.DialogButtonBox.RejectRole }
        }
        onAccepted: {
            var fadeSecs = fade.checked && device.can_volume !== false ? fadeSeconds.value : 0;
            if (endOfTrack.checked && controller.active) {
                controller.send("sleep", {mode: "end_of_track", fade_seconds: fadeSecs});
            } else {
                controller.send("sleep", {minutes: customMinutes.value, fade_seconds: fadeSecs});
            }
        }
        contentItem: ColumnLayout {
            QQC.CheckBox {
                id: endOfTrack
                text: L10n.tr(Qt.locale(), "Stop at end of current track")
                enabled: controller.active
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                contentItem: PC.Label {
                    text: endOfTrack.text
                    font: endOfTrack.font
                    wrapMode: Text.WordWrap
                    leftPadding: endOfTrack.indicator.width + endOfTrack.spacing
                    verticalAlignment: Text.AlignVCenter
                }
            }
            PC.Label { text: L10n.tr(Qt.locale(), "Minutes"); visible: !endOfTrack.checked; Layout.fillWidth: true }
            QQC.SpinBox { id: customMinutes; from: 1; to: 1440; value: 45; editable: true; visible: !endOfTrack.checked; Layout.fillWidth: true }
            QQC.CheckBox {
                id: fade
                text: L10n.tr(Qt.locale(), "Fade out before pausing")
                enabled: device.can_volume !== false
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                contentItem: PC.Label {
                    text: fade.text
                    font: fade.font
                    wrapMode: Text.WordWrap
                    leftPadding: fade.indicator.width + fade.spacing
                    verticalAlignment: Text.AlignVCenter
                }
            }
            PC.Label { text: L10n.tr(Qt.locale(), "Fade duration, seconds"); visible: fade.checked; Layout.fillWidth: true }
            QQC.SpinBox { id: fadeSeconds; from: 5; to: 300; value: 30; editable: true; visible: fade.checked; Layout.fillWidth: true }
            PC.Label {
                Layout.fillWidth: true
                text: L10n.tr(Qt.locale(), "The timer is saved across restarts. The computer must be awake to pause playback.")
                wrapMode: Text.WordWrap
                font.pixelSize: 11
            }
        }
    }
}
