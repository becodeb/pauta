// Remember the browser's time zone (used only to show and schedule times in your own zone).
(function () {
  try {
    var tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (!tz) return;
    var current = (document.cookie.match(/(?:^|; )pauta_tz=([^;]*)/) || [])[1];
    if (decodeURIComponent(current || "") !== tz) {
      document.cookie = "pauta_tz=" + encodeURIComponent(tz) + "; path=/; max-age=31536000; samesite=lax";
      var label = document.querySelector("[data-tz-label]");
      if (label) label.textContent = tz;
    }
    // Every composer form posts its own hidden "tz" field: set them all, so a first visit
    // (before the cookie exists) does not schedule in the server's fallback zone (UTC).
    var fields = document.querySelectorAll('input[name="tz"]');
    for (var i = 0; i < fields.length; i++) fields[i].value = tz;
  } catch (e) { /* time zone stays as the server knows it */ }
})();
