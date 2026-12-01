import QtQuick
import QtTest
import "../../package/contents/ui/TrackActions.js" as TrackActions

TestCase {
    name: "TrackActions"
    function test_search_escapes_metadata_and_uses_https() {
        var query = TrackActions.query("Исполнитель & Artist", "Track / #1?");
        compare(query, "Исполнитель & Artist — Track / #1?");
        compare(TrackActions.searchUrl("youtube_music", query), "https://music.youtube.com/search?q=" + encodeURIComponent(query));
        compare(TrackActions.searchUrl("spotify", query), "https://open.spotify.com/search/" + encodeURIComponent(query));
        compare(TrackActions.query("", "Track"), "Track");
    }

    function test_safe_track_url_and_provider() {
        compare(TrackActions.safeTrackUrl("https://music.youtube.com/watch?v=dQw4w9WgXcQ"), "https://music.youtube.com/watch?v=dQw4w9WgXcQ");
        compare(TrackActions.trackProvider("https://music.youtube.com/watch?v=dQw4w9WgXcQ"), "youtube_music");
        compare(TrackActions.trackProvider("https://www.youtube.com/watch?v=dQw4w9WgXcQ"), "youtube");
        compare(TrackActions.trackProvider("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT"), "spotify");
        compare(TrackActions.trackProvider("https://example.com/track/1"), "generic");
        compare(TrackActions.safeTrackUrl("http://music.youtube.com/watch?v=dQw4w9WgXcQ"), "");
        compare(TrackActions.safeTrackUrl("javascript:alert(1)"), "");
        compare(TrackActions.safeTrackUrl("file:///etc/passwd"), "");
        compare(TrackActions.safeTrackUrl("https://"), "");
        compare(TrackActions.safeTrackUrl("https://user@example.com/a"), "");
        compare(TrackActions.safeTrackUrl("https://example.com/has space"), "");
        compare(TrackActions.safeTrackUrl(""), "");
        compare(TrackActions.trackProvider("http://open.spotify.com/track/1"), "");
    }
}
