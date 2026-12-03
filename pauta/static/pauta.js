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
    var f = document.getElementById("tz");
    if (f) f.value = tz;
  } catch (e) { /* time zone stays as the server knows it */ }
})();
