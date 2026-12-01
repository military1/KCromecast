import QtQuick
import QtTest
import "../../package/contents/ui"

TestCase {
    id: testCase
    name: "Dialogs"
    when: windowShown
    width: 400
    height: 460

    QtObject {
        id: mockController
        property string selectedId: "cast-1"
        property bool reducedMotion: true
        property var youtube: ({connected: false, configured: false, error: ""})
        property var device: ({
            id: "cast-1",
            name: "Living Room",
            model: "Nest Audio",
            app: "YouTube Music",
            transport: "cast",
            service: "youtube_music",
            connection: "CONNECTED",
            diagnostics: {
                app_id: "2DB7CC49",
                model: "Nest Audio",
                connection: "CONNECTED",
                transport: "cast",
                service: "youtube_music",
                supported_commands: ["pause", "seek", "like", "dislike"]
            }
        })
        property var lastRequest: null
        property var sentCommands: []
        property var nextQueueStatus: 200
        property var nextQueueResponse: ({
            supported: true,
            current_index: 0,
            reason: "",
            items: [
                {id: 101, title: "Song A", artist: "Artist A", duration: 185, current: true},
                {id: 102, title: "Song B", artist: "Artist B", duration: 210, current: false}
            ]
        })

        function formatTime(value) {
            var seconds = Math.max(0, Math.floor(Number(value) || 0));
            return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
        }

        function request(method, path, data, done) {
            lastRequest = {method: method, path: path, data: data};
            if (done && path.indexOf("queue?") === 0) {
                done(nextQueueStatus, nextQueueResponse);
            }
        }

        function send(action, value) {
            sentCommands = sentCommands.concat([{action: action, value: value}]);
        }
    }

    DiagnosticsDialog {
        id: diagDialog
        controller: mockController
    }

    QueueView {
        id: queueView
        controller: mockController
    }

    YouTubeSetup {
        id: ytSetup
        controller: mockController
    }

    TextEdit { id: clipboardTarget; visible: false }

    function test_diagnostics_summary_and_copy() {
        var text = diagDialog.summaryText();
        verify(text.indexOf("Living Room") !== -1);
        verify(text.indexOf("Nest Audio") !== -1);
        verify(text.indexOf("2DB7CC49") !== -1);
        verify(text.indexOf("pause, seek, like, dislike") !== -1);
        verify(text.indexOf("content_id") === -1);
        verify(text.indexOf("session_id") === -1);
        diagDialog.copySummary();
        verify(diagDialog.copied);
        clipboardTarget.text = "";
        clipboardTarget.paste();
        compare(clipboardTarget.text, text);
    }

    function test_queue_view_loads_and_checks_jumpable() {
        queueView.refresh();
        compare(mockController.lastRequest.method, "GET");
        compare(mockController.lastRequest.path, "queue?device=cast-1");
        compare(queueView.supported, true);
        compare(queueView.items.length, 2);
        compare(queueView.currentIndex, 0);
        verify(queueView.canJump({id: 102, current: false}));
        verify(!queueView.canJump({id: "yt_vid_12345", current: false}));

        mockController.device = Object.assign({}, mockController.device, {transport: "spotify"});
        verify(!queueView.canJump({id: 102, current: false}));
        mockController.device = Object.assign({}, mockController.device, {transport: "cast"});

        mockController.nextQueueResponse = {supported: false, items: [], current_index: null, reason: "This app does not expose its playback queue."};
        queueView.refresh();
        compare(queueView.supported, false);
        compare(queueView.items.length, 0);
        compare(queueView.reason, "This app does not expose its playback queue.");

        mockController.nextQueueStatus = 502;
        mockController.nextQueueResponse = {error: "The speakers did not respond. Try again."};
        queueView.refresh();
        compare(queueView.items.length, 0);
        verify(queueView.errorText.length > 0);
    }

    function test_youtube_setup_state() {
        compare(ytSetup.yt.connected, false);
        compare(ytSetup.signedInBrowsers.length, 0);

        mockController.youtube = {
            connected: false,
            configured: false,
            mode: "",
            browser: "",
            account: "",
            browsers: [
                {id: "firefox:default-release", browser: "Firefox", profile: "default-release", has_session: true, is_default: true},
                {id: "chrome:Default", browser: "Google Chrome", profile: "Default", has_session: true, is_default: false},
                {id: "brave:Default", browser: "Brave", profile: "Default", has_session: false, is_default: false}
            ],
            error: ""
        };
        compare(ytSetup.signedInBrowsers.length, 2);
        compare(ytSetup.browserLabel(ytSetup.signedInBrowsers[0], false), "Firefox");
        verify(ytSetup.browserLabel(ytSetup.signedInBrowsers[0], true).indexOf("Firefox") !== -1);
        compare(ytSetup.browserLabel({browser: "Firefox", profile: "Work"}, false), "Firefox (Work)");

        ytSetup.importBrowser("firefox:default-release");
        compare(mockController.lastRequest.method, "POST");
        compare(mockController.lastRequest.path, "youtube/import_browser");
        compare(mockController.lastRequest.data.browser, "firefox:default-release");

        ytSetup.refreshBrowsers();
        compare(mockController.lastRequest.method, "POST");
        compare(mockController.lastRequest.path, "youtube/refresh_browsers");

        mockController.youtube = {
            connected: true,
            configured: true,
            mode: "browser",
            browser: "Google Chrome",
            account: "Alex",
            browsers: [],
            error: ""
        };
        compare(ytSetup.yt.connected, true);
        verify(ytSetup.connectedSummary.indexOf("Google Chrome") !== -1);
        verify(ytSetup.connectedSummary.indexOf("Alex") !== -1);
    }
}
