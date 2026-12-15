// Darstellung früh setzen (vor dem ersten Zeichnen), damit die Seite nicht kurz hell aufblitzt.
(function () {
  document.documentElement.classList.add("js");
  try {
    var t = localStorage.getItem("homepbx-theme");
    if (t === "light" || t === "dark") document.documentElement.setAttribute("data-theme", t);
  } catch (e) { /* ohne localStorage: Systemeinstellung */ }
})();
