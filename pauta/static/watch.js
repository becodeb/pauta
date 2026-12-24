// Watch list: load each video only when it nears the screen, keep one playing at a time,
// and approve pending drafts in place ("Approve + Public" accounts only; the server re-validates).
(function () {
  var list = document.getElementById("wlist");
  if (!list) return;
  var videos = Array.prototype.slice.call(list.querySelectorAll("video[data-src]"));

  function load(v) {
    if (v.dataset.src) { v.src = v.dataset.src; v.preload = "metadata"; delete v.dataset.src; }
  }
  if ("IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) { if (e.isIntersecting) { load(e.target); io.unobserve(e.target); } });
    }, { rootMargin: "300px 0px" });
    videos.forEach(function (v) { io.observe(v); });
  } else {
    videos.forEach(load);
  }

  list.addEventListener("play", function (e) {
    videos.forEach(function (o) { if (o !== e.target && !o.paused) o.pause(); });
  }, true);

  list.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-approve]");
    if (!btn) return;
    var row = btn.closest(".wrow");
    var data = new URLSearchParams();
    data.set("csrf", list.dataset.csrf);
    data.set("privacy", "PUBLIC_TO_EVERYONE");
    data.set("consent", "1"); // pressing "Approve + Public" is the user's consent
    if (btn.dataset.comment) data.set("allow_comment", "1");
    if (btn.dataset.aigc) data.set("aigc", "1");
    var box = row.querySelector(".aerr");
    box.hidden = true;
    btn.disabled = true;
    fetch("/approve/" + row.dataset.id, {
      method: "POST", body: data, credentials: "same-origin", headers: { "Accept": "application/json" }
    }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok && j.ok, message: j.message }; },
                           function () { return { ok: false }; });
    }).then(function (res) {
      if (res.ok) {
        var state = row.querySelector(".wstate");
        state.textContent = list.dataset.mScheduled || state.textContent;
        state.classList.remove("wpending");
        btn.remove();
      } else {
        box.textContent = res.message || list.dataset.mError;
        box.hidden = false;
        btn.disabled = false;
      }
    }).catch(function () {
      box.textContent = list.dataset.mError;
      box.hidden = false;
      btn.disabled = false;
    });
  });
})();
