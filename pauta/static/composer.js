// Composer behaviour. The server re-validates everything; this only guides the user.
(function () {
  document.querySelectorAll("form.composer").forEach(init);

  function init(f) {
  var q = function (s) { return f.querySelector(s); };
  var qa = function (s) { return f.querySelectorAll(s); };
  var priv = q("[name=privacy]"), com = q("[name=commercial]"), org = q("[name=brand_organic]"),
      paid = q("[name=brand_content]"), consent = q("[name=consent]"), cap = q("[name=caption]"),
      when = q("[name=schedule_at]"), now = q("button[value=now]") || { disabled: false }, sch = q("button[value=schedule]"),
      blocker = q("[data-block]"), count = q("[data-count]"), maxDur = parseFloat(f.dataset.max || "0"),
      dur = parseFloat(f.dataset.dur || "0"), video = f.querySelector("video");
  var show = function (sel, on) { qa(sel).forEach(function (e) { e.hidden = !on; }); };

  function update() {
    var c = com.checked, o = c && org.checked, p = c && paid.checked, why = "", whySchedule = "";
    show("[data-commercial]", c);
    show("[data-need]", c && !o && !p);
    show("[data-label=organic]", o && !p);
    show("[data-label=paid]", p);
    show("[data-decl=music]", !p);
    show("[data-decl=branded]", p);
    var so = priv.querySelector("option[value=SELF_ONLY]");
    if (so) { so.disabled = p; so.title = p ? f.dataset.mBranded : ""; }
    show("[data-note=private]", p);
    if (p && priv.value === "SELF_ONLY") priv.value = "";
    if (count) count.textContent = cap.value.length + " / " + cap.maxLength;
    if (!priv.value) why = f.dataset.mPrivacy;
    else if (c && !o && !p) why = f.dataset.mCommercial;
    else if (maxDur && dur && dur > maxDur) why = f.dataset.mOver;
    else if (!consent.checked) why = f.dataset.mConsent;
    if (!when.value) whySchedule = f.dataset.mSchedule;
    blocker.textContent = why || "";
    // A filled-in date means "Schedule": posting right away would ignore it, so that button is off.
    now.disabled = !!why || !!when.value;
    sch.disabled = !!why || !!whySchedule;
  }
  if (video) {
    video.addEventListener("loadedmetadata", function () {
      if (!dur && isFinite(video.duration)) dur = video.duration;
      show("[data-over]", maxDur && dur > maxDur);
      update();
    });
  }
  f.addEventListener("input", update);
  f.addEventListener("change", update);
  update();
  }
})();
