.pragma library

function query(artist, title) {
    return [String(artist || "").trim(), String(title || "").trim()].filter(function(part) { return part.length > 0; }).join(" — ");
}

function searchUrl(provider, text) {
    var encoded = encodeURIComponent(text);
    if (provider === "youtube_music") return "https://music.youtube.com/search?q=" + encoded;
    if (provider === "spotify") return "https://open.spotify.com/search/" + encoded;
    return "https://www.google.com/search?q=" + encoded;
}

function safeTrackUrl(url) {
    var text = String(url || "").trim();
    if (!text || /[\x00-\x1f\x7f\s]/.test(text)) return "";
    if (!/^https:\/\/[^\/\s@?#]+(?::\d+)?(?:[\/?#][^\s]*)?$/.test(text)) return "";
    return text;
}

function trackProvider(url) {
    var safe = safeTrackUrl(url);
    if (!safe) return "";
    var match = /^https:\/\/([^\/:?#]+)/i.exec(safe);
    var host = match ? match[1].toLowerCase() : "";
    if (host === "music.youtube.com") return "youtube_music";
    if (host === "www.youtube.com" || host === "youtube.com" || host === "m.youtube.com" || host === "youtu.be") return "youtube";
    if (host === "open.spotify.com") return "spotify";
    return "generic";
}
