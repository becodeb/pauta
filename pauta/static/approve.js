// Quick approval rows. The server re-validates everything; this only collects the user's choices.
(function () {
  var list = document.getElementById("alist");
  if (!list) return;
  var videos = list.querySelectorAll("video");

  function toggleVideo(v) {
    if (v.paused) {
      videos.forEach(function (o) { if (o !== v) o.pause(); });
      v.play();
    } else {
      v.pause();
    }
  }

  list.addEventListener("click", function (e) {
    var row = e.target.closest(".arow");
    if (!row) return;
    var video = e.target.closest("video");
    if (video) { toggleVideo(video); return; }
    var chip = e.target.closest(".chip");
    if (chip) { pick(row, chip); return; }
    var go = e.target.closest("[data-approve]");
    if (go) { approve(row, go); return; }
    if (e.target.closest("[data-branded]")) {
      // Branded content needs the full draft: its disclosure rules are not handled inline.
      window.location.href = row.dataset.open;
      return;
    }
    // Anything else in the row (but not a control or a link) opens the full draft.
    if (!e.target.closest("a, button, input, label, select, textarea")) window.location.href = row.dataset.open;
  });

  list.addEventListener("keydown", function (e) {
    var video = e.target.closest && e.target.closest("video");
    if (video && (e.key === " " || e.key === "Enter")) { e.preventDefault(); toggleVideo(video); }
  });

  function pick(row, chip) {
    row.querySelectorAll(".chip").forEach(function (c) { c.setAttribute("aria-pressed", c === chip ? "true" : "false"); });
    row.querySelector("[data-approve]").disabled = false;
  }

  function showError(row, text) {
    var box = row.querySelector(".aerr");
    box.textContent = text;
    box.hidden = false;
  }

  function approve(row, btn) {
    // One-tap accounts: the button itself names the privacy level ("Approve + Public").
    var chosen = btn.dataset.privacy ? btn : row.querySelector(".chip[aria-pressed=true]");
    if (!chosen) return;
    var data = new URLSearchParams();
    data.set("csrf", list.dataset.csrf);
    data.set("privacy", chosen.dataset.privacy);
    data.set("consent", "1"); // pressing Approve is the user's consent
    ["allow_comment", "allow_duet", "allow_stitch", "aigc"].forEach(function (n) {
      var box = row.querySelector("input[name=" + n + "]");
      if (box && box.checked && !box.disabled) data.set(n, "1");
    });
    row.querySelector(".aerr").hidden = true;
    btn.disabled = true;
    fetch("/approve/" + row.dataset.id, {
      method: "POST", body: data, credentials: "same-origin", headers: { "Accept": "application/json" }
    }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok && j.ok, message: j.message }; },
                           function () { return { ok: false }; });
    }).then(function (res) {
      if (res.ok) {
        row.remove();
        if (!list.querySelector(".arow")) document.getElementById("adone").hidden = false;
      } else {
        showError(row, res.message || list.dataset.mError);
        btn.disabled = false;
      }
    }).catch(function () {
      showError(row, list.dataset.mError);
      btn.disabled = false;
    });
  }
})();
