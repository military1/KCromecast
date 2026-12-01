import "Locale.js" as L10n
import "SnapshotOrder.js" as SnapshotOrder
import QtQuick
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PC
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.plasmoid

PlasmoidItem {
    id: root
    property var devices: []
    property var sleepTimer: ({ remaining: 0, device: "", minutes: 0, mode: "timer", fade_seconds: 0, fading: false })
    property bool online: false
    property bool reading: false
    property var requests: []
    property var commandQueue: []
    property bool commandRunning: false
    property bool closing: false
    property bool selectionSynced: false
    property bool hadConnection: false
    property var snapshotOrder: SnapshotOrder.create()
    property real sampledAt: 0
    property real displayClock: Date.now()
    property var spotify: ({connected: false, client_id: "", error: ""})
    property var youtube: ({connected: false, configured: false, mode: "", browser: "", account: "", browsers: [], error: ""})
    property var preferences: ({hidden: [], pinned: [], follow_active: false})
    property string errorText: ""
    readonly property bool busy: commandRunning
    readonly property string selectedId: Plasmoid.configuration.preferredDevice
    readonly property var device: devices.find(d => d.id === selectedId) || ({})
    readonly property bool available: online && !!device.connected
    readonly property bool active: available && ["PLAYING", "PAUSED", "BUFFERING"].includes(device.state)
    readonly property bool playing: active && device.state !== "PAUSED"
    readonly property string sleepDevice: sleepTimer.device || sleepTimer.device_id || ""
    readonly property bool sleepEndOfTrack: sleepDevice === selectedId && sleepTimer.mode === "end_of_track"
    readonly property int sleepRemaining: (sleepDevice === selectedId && sleepTimer.mode !== "end_of_track")
        ? Math.max(0, Math.ceil(((sleepTimer.deadline || sleepTimer.ends_at || 0) * 1000 - displayClock) / 1000)) : 0
    readonly property bool sleepActive: sleepEndOfTrack || sleepRemaining > 0
    readonly property real playbackPosition: {
        var position = Number(device.position) || 0;
        var rate = Number(device.playback_rate);
        if (!(rate > 0)) rate = 1;
        if (playing && device.state === "PLAYING") position += Math.max(0, (displayClock - sampledAt) / 1000) * rate;
        return device.duration ? Math.min(position, device.duration) : position;
    }
    readonly property bool reducedMotion: Plasmoid.configuration.reduceMotion
    readonly property string panelLabelText: {
        var parts = [];
        if (Plasmoid.configuration.showPanelTrack && active && device.title) parts.push(device.title);
        if (Plasmoid.configuration.showPanelVolume && available && device.can_volume !== false) {
            parts.push(device.muted ? L10n.tr(Qt.locale(), "Muted") : Math.round(device.volume || 0) + "%");
        }
        return parts.join(" · ");
    }

    Plasmoid.title: "KCromecast"
    Plasmoid.icon: Qt.resolvedUrl("../icons/kcromecast.svg")
    Plasmoid.status: PlasmaCore.Types.ActiveStatus
    Plasmoid.backgroundHints: PlasmaCore.Types.DefaultBackground | PlasmaCore.Types.ConfigurableBackground
    Plasmoid.onActivated: root.expanded = !root.expanded
    Plasmoid.contextualActions: [
        PlasmaCore.Action {
            text: root.playing ? L10n.tr(Qt.locale(), "Pause") : L10n.tr(Qt.locale(), "Play")
            icon.name: root.playing ? "media-playback-pause" : "media-playback-start"
            enabled: root.available && (root.device.state === "PAUSED" || !!root.device.can_pause) && (root.active || root.device.transport === "spotify") && !root.busy
            onTriggered: root.send("toggle")
        },
        PlasmaCore.Action {
            text: root.device.muted ? L10n.tr(Qt.locale(), "Unmute") : L10n.tr(Qt.locale(), "Mute")
            icon.name: root.device.muted ? "audio-volume-muted" : "audio-volume-high"
            enabled: root.available && root.device.transport !== "spotify"
            onTriggered: root.send("mute")
        },
        PlasmaCore.Action {
            text: L10n.tr(Qt.locale(), "Reconnect speakers")
            icon.name: "view-refresh"
            onTriggered: root.refresh()
        },
        PlasmaCore.Action {
            text: L10n.tr(Qt.locale(), "Stop casting")
            icon.name: "media-playback-stop"
            enabled: root.active
            onTriggered: root.send("stop")
        }
    ]
    preferredRepresentation: compactRepresentation
    toolTipMainText: root.active ? root.device.title || "KCromecast" : "KCromecast"
    toolTipSubText: root.active ? (root.device.artist || "") + "\n" + (root.device.name || "")
        + "\n" + L10n.tr(Qt.locale(), "Middle-click: pause · Scroll: volume")
        : L10n.tr(Qt.locale(), "Music on your speakers. Control from here.")

    function formatTime(value) {
        var seconds = Math.max(0, Math.floor(Number(value) || 0));
        var minutes = Math.floor(seconds / 60);
        return minutes + ":" + String(seconds % 60).padStart(2, "0");
    }

    function applySnapshot(data) {
        if (!SnapshotOrder.accept(root.snapshotOrder, data)) return;
        root.sampledAt = Date.now();
        root.displayClock = root.sampledAt;
        root.hadConnection = true;
        root.online = true;
        if (JSON.stringify(root.devices) !== JSON.stringify(data.devices || [])) root.devices = data.devices || [];
        root.spotify = data.spotify || ({connected: false, client_id: "", error: ""});
        root.youtube = data.youtube || ({connected: false, configured: false, mode: "", browser: "", account: "", browsers: [], error: ""});
        root.preferences = data.preferences || ({hidden: [], pinned: [], follow_active: false});
        root.sleepTimer = data.sleep || ({ remaining: 0, device: "", mode: "timer", fade_seconds: 0, fading: false });
        if (data.error) root.errorText = L10n.tr(Qt.locale(), data.error);
        if (!root.selectionSynced && root.selectedId && root.devices.some(d => d.id === root.selectedId)) {
            root.selectionSynced = true;
            if (data.selected !== root.selectedId) root.selectDevice(root.selectedId);
        } else if (!root.selectedId || root.selectionSynced) {
            if (data.selected) Plasmoid.configuration.preferredDevice = data.selected;
        }
    }

    function request(method, path, data, done) {
        if (root.closing) return;
        var xhr = new XMLHttpRequest();
        var finished = false;
        var item = {xhr: xhr, deadline: Date.now() + (method === "GET" ? 5000 : 25000)};
        function finish() {
            if (finished || root.closing) return;
            finished = true;
            root.requests = root.requests.filter(r => r !== item);
            var response = {};
            try { response = JSON.parse(xhr.responseText); } catch (error) {}
            if (xhr.status === 200 && response.instance) root.applySnapshot(response);
            else if (method === "GET" && !events.connected) root.online = false;
            if (done) done(xhr.status, response);
        }
        item.finish = finish;
        xhr.open(method, "http://127.0.0.1:17844/v1/" + path);
        xhr.setRequestHeader("Authorization", "Bearer " + Plasmoid.configuration.backendToken);
        if (method === "POST") xhr.setRequestHeader("Content-Type", "application/json");
        xhr.onreadystatechange = function() { if (xhr.readyState === XMLHttpRequest.DONE) finish(); };
        root.requests = root.requests.concat([item]);
        xhr.send(data === null ? "" : JSON.stringify(data));
    }

    function readState() {
        if (root.reading) return;
        root.reading = true;
        root.request("GET", "state", null, function() { root.reading = false; });
    }

    function refresh() {
        root.request("POST", "reconnect", {}, function() { root.readState(); });
    }

    function selectDevice(id) {
        root.errorText = "";
        root.commandQueue = [];
        root.selectionSynced = true;
        root.request("POST", "select", {device: id}, function(status, response) {
            if (status !== 200) { root.commandQueue = []; root.showError(response.error || "The speakers did not respond. Try again."); }
        });
    }

    function showError(message) {
        root.errorText = L10n.tr(Qt.locale(), message);
        dismissError.restart();
    }

    function updatePreferences(payload, done) {
        root.errorText = "";
        root.request("POST", "preferences", payload, function(status, response) {
            if (status !== 200) root.showError((response && response.error) || "The speakers did not respond. Try again.");
            if (done) done(status, response);
        });
    }

    function send(action, value) {
        if (!root.selectedId || (!root.available && action !== "sleep" && action !== "recover")) return;
        var job = {device: root.selectedId, action: action, value: value};
        var queue = root.commandQueue.slice();
        var last = queue.length ? queue[queue.length - 1] : null;
        if (last && last.device === job.device && last.action === action && ["volume", "seek", "volume_delta", "seek_delta"].includes(action)) {
            if (action === "volume_delta") job.value = Math.max(-10, Math.min(10, Number(last.value) + Number(value)));
            if (action === "seek_delta") job.value = Math.max(-30, Math.min(30, Number(last.value) + Number(value)));
            queue[queue.length - 1] = job;
        } else if (queue.length < 8) queue.push(job);
        root.commandQueue = queue;
        root.runNextCommand();
    }

    function runNextCommand() {
        if (root.commandRunning || !root.commandQueue.length) return;
        var queue = root.commandQueue.slice();
        var job = queue.shift();
        root.commandQueue = queue;
        root.commandRunning = true;
        root.errorText = "";
        root.request("POST", "command", job, function(status, response) {
            root.commandRunning = false;
            if (status !== 200) { root.commandQueue = []; root.showError(response.error || "The speakers did not respond. Try again."); }
            root.runNextCommand();
        });
    }

    EventConnection {
        id: events
        token: Plasmoid.configuration.backendToken
        onSnapshot: function(data) { root.applySnapshot(data); }
        onRaiseRequested: root.expanded = true
        onConnectedChanged: if (!connected) root.readState()
    }
    Timer {
        interval: root.online ? 30000 : 5000
        running: !events.connected
        repeat: true
        triggeredOnStart: true
        onTriggered: root.readState()
    }
    Timer {
        interval: 1000
        running: root.expanded && (root.playing || root.sleepRemaining > 0)
        repeat: true
        onTriggered: root.displayClock = Date.now()
    }
    Timer {
        interval: 250
        running: root.requests.length > 0
        repeat: true
        onTriggered: {
            var expired = root.requests.filter(r => r.deadline <= Date.now());
            for (var item of expired) { item.xhr.abort(); item.finish(); }
        }
    }
    Timer { id: dismissError; interval: 10000; onTriggered: root.errorText = "" }
    onExpandedChanged: function(value) {
        if (value) { root.displayClock = Date.now(); if (!events.connected) root.readState(); }
    }
    Component.onDestruction: {
        root.closing = true;
        for (var item of root.requests) item.xhr.abort();
    }

    compactRepresentation: MouseArea {
        id: compact
        readonly property bool horizontalPanel: Plasmoid.formFactor === PlasmaCore.Types.Horizontal
        readonly property bool showLabel: horizontalPanel && root.panelLabelText.length > 0
        Layout.minimumWidth: showLabel ? Math.min(200, compactRow.implicitWidth + 8) : -1
        Layout.preferredWidth: showLabel ? Math.min(200, compactRow.implicitWidth + 8) : -1
        Layout.maximumWidth: showLabel ? 210 : -1
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        property int volumeDelta: 0
        onClicked: mouse => {
            if (mouse.button === Qt.MiddleButton && root.active) root.send("toggle");
            else root.expanded = !root.expanded;
        }
        onWheel: wheel => {
            if (root.available) {
                volumeDelta = Math.max(-10, Math.min(10, volumeDelta + (wheel.angleDelta.y > 0 ? 2 : -2)));
                volumeWheel.restart();
            }
            wheel.accepted = true;
        }
        Timer {
            id: volumeWheel
            interval: 140
            onTriggered: { root.send("volume_delta", compact.volumeDelta); compact.volumeDelta = 0; }
        }
        RowLayout {
            id: compactRow
            anchors.fill: parent
            anchors.leftMargin: compact.showLabel ? 2 : 0
            anchors.rightMargin: compact.showLabel ? 4 : 0
            spacing: 5
            Item {
                Layout.preferredWidth: compact.showLabel ? Math.max(18, compact.height - 4) : compact.width
                Layout.preferredHeight: compact.showLabel ? Math.max(18, compact.height - 4) : compact.height
                Layout.fillWidth: !compact.showLabel
                Layout.fillHeight: !compact.showLabel
                Layout.alignment: Qt.AlignVCenter
                Image {
                    anchors.fill: parent
                    anchors.margins: 2
                    source: Qt.resolvedUrl("../icons/kcromecast.svg")
                    fillMode: Image.PreserveAspectFit
                    smooth: true
                    opacity: compact.containsMouse ? 1 : 0.9
                }
                Rectangle {
                    anchors.right: parent.right
                    anchors.bottom: parent.bottom
                    anchors.margins: 3
                    width: 8; height: 8; radius: 4
                    visible: root.active
                    color: root.playing ? "#7ce6b3" : "#f2cf87"
                    border.color: Kirigami.Theme.backgroundColor
                    border.width: 1
                }
            }
            PC.Label {
                visible: compact.showLabel
                text: root.panelLabelText
                elide: Text.ElideRight
                Layout.maximumWidth: 164
                Layout.alignment: Qt.AlignVCenter
                font.pixelSize: Math.max(10, Math.min(12, Math.round(compact.height * 0.42)))
                opacity: compact.containsMouse ? 1 : 0.92
            }
        }
    }

    fullRepresentation: Player {
        controller: root
    }
}
