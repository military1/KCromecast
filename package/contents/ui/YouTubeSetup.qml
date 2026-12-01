import QtQuick
import QtQuick.Controls as QQC
import QtQuick.Layouts
import org.kde.kirigami as Kirigami
import org.kde.plasma.components as PC
import "Locale.js" as L10n
import "TrackActions.js" as TrackActions

QQC.Dialog {
    id: setup
    required property var controller
    property bool working: false
    property bool showAdvancedOAuth: false
    property string message: ""
    readonly property var yt: (controller && controller.youtube)
        ? controller.youtube
        : ({connected: false, configured: false, mode: "", browser: "", account: "", browsers: [], error: ""})
    readonly property var signedInBrowsers: {
        var list = yt && Array.isArray(yt.browsers) ? yt.browsers : [];
        return list.filter(function(b) { return b && b.has_session; });
    }
    readonly property string connectedSummary: {
        if (!yt.connected) return "";
        if (yt.mode === "browser") {
            if (yt.browser && yt.account) return L10n.tr(Qt.locale(), "Connected via %1 · %2", yt.browser, yt.account);
            if (yt.browser) return L10n.tr(Qt.locale(), "Connected via %1", yt.browser);
            return L10n.tr(Qt.locale(), "YouTube account connected");
        }
        return L10n.tr(Qt.locale(), "Connected via Google OAuth");
    }

    title: "YouTube Music"
    modal: true
    width: 332
    anchors.centerIn: parent

    function browserLabel(entry, includeDefault) {
        if (!entry) return "";
        var name = String(entry.browser || entry.id || "");
        var profile = String(entry.profile || "");
        if (profile && profile !== "Default" && profile !== "default-release") name += " (" + profile + ")";
        if (includeDefault && entry.is_default) name += " · " + L10n.tr(Qt.locale(), "default");
        return name;
    }

    function importBrowser(browserId) {
        if (!setup.controller) return;
        setup.working = true;
        setup.message = "";
        var payload = browserId ? {browser: browserId} : {};
        setup.controller.request("POST", "youtube/import_browser", payload, function(status, response) {
            setup.working = false;
            if (status !== 200) {
                setup.message = (response && response.error)
                    ? L10n.tr(Qt.locale(), response.error)
                    : L10n.tr(Qt.locale(), "YouTube did not respond. Try again.");
            }
        });
    }

    function refreshBrowsers() {
        if (!setup.controller) return;
        setup.working = true;
        setup.message = "";
        setup.controller.request("POST", "youtube/refresh_browsers", {}, function(status, response) {
            setup.working = false;
            if (status !== 200) {
                setup.message = (response && response.error)
                    ? L10n.tr(Qt.locale(), response.error)
                    : L10n.tr(Qt.locale(), "YouTube did not respond. Try again.");
            }
        });
    }

    footer: QQC.DialogButtonBox {
        QQC.Button {
            text: L10n.tr(Qt.locale(), "Close")
            QQC.DialogButtonBox.buttonRole: QQC.DialogButtonBox.RejectRole
        }
    }

    onOpened: {
        if (yt.client_id) clientId.text = yt.client_id;
        clientSecret.text = "";
        message = "";
        showAdvancedOAuth = false;
        if (!yt.connected && controller && controller.request) {
            controller.request("POST", "youtube/refresh_browsers", {}, null);
        }
    }

    contentItem: ColumnLayout {
        spacing: 10

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 10
            visible: !!setup.yt.connected

            PC.Label {
                Layout.fillWidth: true
                text: setup.connectedSummary
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
            }
            PC.Label {
                Layout.fillWidth: true
                text: L10n.tr(Qt.locale(), "Like, Dislike, and YouTube Music queue are ready.")
                font.pixelSize: 11
                opacity: 0.78
                wrapMode: Text.WordWrap
            }
            QQC.Button {
                Layout.fillWidth: true
                visible: setup.yt.mode === "browser"
                text: L10n.tr(Qt.locale(), "Refresh session")
                icon.name: "view-refresh"
                enabled: !setup.working
                onClicked: setup.importBrowser("")
            }
            QQC.Button {
                Layout.fillWidth: true
                text: L10n.tr(Qt.locale(), "Disconnect account")
                enabled: !setup.working
                onClicked: {
                    setup.working = true;
                    setup.message = "";
                    setup.controller.request("POST", "youtube/disconnect", {}, function(status, response) {
                        setup.working = false;
                        if (status !== 200) setup.message = (response && response.error)
                            ? L10n.tr(Qt.locale(), response.error)
                            : L10n.tr(Qt.locale(), "YouTube did not respond. Try again.");
                    });
                }
            }
        }

        ColumnLayout {
            Layout.fillWidth: true
            spacing: 10
            visible: !setup.yt.connected

            PC.Label {
                Layout.fillWidth: true
                visible: setup.signedInBrowsers.length > 0
                text: L10n.tr(Qt.locale(), "Reuse your local browser's YouTube Music session to rate tracks and view the queue — no API keys required.")
                wrapMode: Text.WordWrap
            }

            QQC.Button {
                Layout.fillWidth: true
                highlighted: true
                visible: setup.signedInBrowsers.length === 1
                text: setup.signedInBrowsers.length === 1
                    ? L10n.tr(Qt.locale(), "Connect from %1", setup.browserLabel(setup.signedInBrowsers[0], false))
                    : ""
                enabled: !setup.working
                onClicked: setup.importBrowser(setup.signedInBrowsers[0].id)
            }

            QQC.ComboBox {
                id: browserCombo
                Layout.fillWidth: true
                visible: setup.signedInBrowsers.length > 1
                enabled: !setup.working
                model: setup.signedInBrowsers.map(function(entry) { return setup.browserLabel(entry, true); })
                Accessible.name: L10n.tr(Qt.locale(), "Browser profile")
            }

            QQC.Button {
                Layout.fillWidth: true
                highlighted: true
                visible: setup.signedInBrowsers.length > 1
                text: L10n.tr(Qt.locale(), "Connect from browser")
                enabled: !setup.working && browserCombo.currentIndex >= 0
                onClicked: setup.importBrowser(setup.signedInBrowsers[browserCombo.currentIndex].id)
            }

            PC.Label {
                Layout.fillWidth: true
                visible: setup.signedInBrowsers.length === 0
                text: L10n.tr(Qt.locale(), "Sign in to YouTube Music in your default browser, then click Refresh.")
                wrapMode: Text.WordWrap
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                visible: setup.signedInBrowsers.length === 0
                QQC.Button {
                    Layout.fillWidth: true
                    highlighted: true
                    text: L10n.tr(Qt.locale(), "Open YouTube Music")
                    onClicked: Qt.openUrlExternally("https://music.youtube.com")
                }
                QQC.Button {
                    text: L10n.tr(Qt.locale(), "Refresh")
                    icon.name: "view-refresh"
                    enabled: !setup.working
                    onClicked: setup.refreshBrowsers()
                }
            }

            QQC.ToolButton {
                Layout.fillWidth: true
                text: (setup.showAdvancedOAuth ? "▾ " : "▸ ") + L10n.tr(Qt.locale(), "Advanced: Google OAuth API")
                font.pixelSize: 11
                opacity: 0.8
                onClicked: setup.showAdvancedOAuth = !setup.showAdvancedOAuth
            }

            ColumnLayout {
                Layout.fillWidth: true
                spacing: 8
                visible: setup.showAdvancedOAuth

                QQC.TextField {
                    id: clientId
                    Layout.fillWidth: true
                    placeholderText: L10n.tr(Qt.locale(), "Google OAuth Client ID")
                    enabled: !setup.working
                    selectByMouse: true
                    maximumLength: 256
                    Accessible.name: L10n.tr(Qt.locale(), "Google OAuth Client ID")
                }
                QQC.TextField {
                    id: clientSecret
                    Layout.fillWidth: true
                    placeholderText: L10n.tr(Qt.locale(), "Client Secret (optional)")
                    echoMode: TextInput.Password
                    enabled: !setup.working
                    selectByMouse: true
                    maximumLength: 256
                    Accessible.name: L10n.tr(Qt.locale(), "Client Secret (optional)")
                }
                PC.Label {
                    Layout.fillWidth: true
                    text: L10n.tr(Qt.locale(), "Register this redirect URI in Google Cloud Console:")
                    wrapMode: Text.WordWrap
                    font.pixelSize: 11
                }
                SelectableText {
                    text: setup.yt.redirect_uri || "http://127.0.0.1:17844/youtube/callback"
                    font.pixelSize: 11
                    maximumLines: 2
                }
                QQC.Button {
                    text: L10n.tr(Qt.locale(), "Open Google Cloud Console")
                    Layout.fillWidth: true
                    onClicked: Qt.openUrlExternally("https://console.cloud.google.com/apis/credentials")
                }
                QQC.Button {
                    Layout.fillWidth: true
                    text: L10n.tr(Qt.locale(), "Sign in with Google")
                    enabled: !setup.working && clientId.text.trim().length > 0
                    onClicked: {
                        setup.working = true;
                        setup.message = "";
                        setup.controller.request("POST", "youtube/authorize", {
                            client_id: clientId.text.trim(),
                            client_secret: clientSecret.text.trim()
                        }, function(status, response) {
                            setup.working = false;
                            var authUrl = TrackActions.safeTrackUrl((response && (response.url || response.authorization_url)) || "");
                            if (status === 200 && authUrl) {
                                Qt.openUrlExternally(authUrl);
                                setup.message = L10n.tr(Qt.locale(), "Complete sign-in in your browser, then return here.");
                            } else {
                                setup.message = (response && response.error)
                                    ? L10n.tr(Qt.locale(), response.error)
                                    : L10n.tr(Qt.locale(), "YouTube did not respond. Try again.");
                            }
                        });
                    }
                }
            }
        }

        PC.Label {
            visible: text.length > 0
            text: setup.message || L10n.tr(Qt.locale(), setup.yt.error || "")
            Layout.fillWidth: true
            wrapMode: Text.WordWrap
            font.pixelSize: 11
        }
    }
}
