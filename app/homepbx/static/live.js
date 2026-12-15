// Aktive Gespräche: Inhalt alle 3 Sekunden neu laden, ohne die ganze Seite neu aufzubauen.
(function () {
  async function refresh() {
    try {
      const r = await fetch(location.pathname, { headers: { "Accept": "text/html" }, cache: "no-store" });
      if (r.redirected || !r.ok) return;
      const doc = new DOMParser().parseFromString(await r.text(), "text/html");
      const fresh = doc.getElementById("live");
      const cur = document.getElementById("live");
      if (fresh && cur) cur.innerHTML = fresh.innerHTML;
    } catch (e) { /* nächster Versuch */ }
  }
  setInterval(refresh, 3000);
})();
