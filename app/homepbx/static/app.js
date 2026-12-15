// Seitenmenü auf schmalen Bildschirmen: per Knopf, Escape und Klick daneben bedienbar.
(function () {
  var btn = document.querySelector(".burger");
  var side = document.getElementById("seitenmenue");
  if (!btn || !side) return;
  function set(open) {
    document.body.classList.toggle("nav-open", open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) { var first = side.querySelector("a"); if (first) first.focus(); }
  }
  btn.addEventListener("click", function () { set(!document.body.classList.contains("nav-open")); });
  var back = document.querySelector(".nav-backdrop");
  if (back) back.addEventListener("click", function () { set(false); });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && document.body.classList.contains("nav-open")) { set(false); btn.focus(); }
  });
})();

// Drucken-Knopf (z. B. Notfall-Codes) ohne Inline-Skript
document.querySelectorAll(".print-button").forEach(function (b) {
  b.addEventListener("click", function () { window.print(); });
});

// Rückfrage vor endgültigem Löschen: <form data-confirm="Text"> (ohne Inline-Skript, CSP-tauglich)
document.querySelectorAll("form[data-confirm]").forEach(function (f) {
  f.addEventListener("submit", function (e) {
    if (!window.confirm(f.getAttribute("data-confirm"))) e.preventDefault();
  });
});

// Darstellung: Automatisch (Systemeinstellung), Hell oder Dunkel; gemerkt im Browser
(function () {
  var box = document.querySelector(".theme-switch");
  var sel = box && box.querySelector("select");
  if (!sel) return;
  var cur = "auto";
  try { cur = localStorage.getItem("homepbx-theme") || "auto"; } catch (e) {}
  sel.value = cur;
  box.hidden = false;
  sel.addEventListener("change", function () {
    var v = sel.value;
    if (v === "light" || v === "dark") document.documentElement.setAttribute("data-theme", v);
    else document.documentElement.removeAttribute("data-theme");
    try { if (v === "auto") localStorage.removeItem("homepbx-theme"); else localStorage.setItem("homepbx-theme", v); } catch (e) {}
  });
})();

// Sprache: sofort beim Wechsel umschalten (ohne JavaScript per Knopf „OK“)
document.querySelectorAll(".lang-switch select").forEach(function (sel) {
  sel.addEventListener("change", function () { sel.form.submit(); });
});

// Auswahlfelder mit data-autosubmit schicken ihr Formular bei jeder Änderung ab (ohne Skript: Knopf „Anzeigen“)
document.querySelectorAll("select[data-autosubmit]").forEach(function (s) {
  s.addEventListener("change", function () { s.form.submit(); });
});

// Seitenmenü: die aktuelle Seite im (scrollbaren) Menü sichtbar halten
(function () {
  var on = document.querySelector("#seitenmenue nav a.on");
  if (on && on.scrollIntoView) on.scrollIntoView({ block: "nearest" });
})();
