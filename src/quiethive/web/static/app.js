// QuietHive — comportements de l'interface (sans script inline : CSP stricte). Tabler fournit Bootstrap.
(function () {
  "use strict";
  const csrf = () => (document.querySelector('meta[name="csrf"]') || {}).content || "";

  document.addEventListener("htmx:configRequest", (e) => {
    e.detail.headers["X-CSRF-Token"] = csrf();
  });

  // Modale unique : tout contenu chargé dans #modale-contenu ouvre la boîte de dialogue
  const modaleEl = () => document.getElementById("modale");
  const modale = () => (window.tabler && modaleEl() ? window.tabler.Modal.getOrCreateInstance(modaleEl()) : null);
  document.addEventListener("htmx:afterSwap", (e) => {
    const t = e.detail.target;
    if (!t) return;
    if (t.id === "modale-contenu") {
      const m = modale();
      if (m && !modaleEl().classList.contains("show")) m.show();
    }
    if (t.id === "toast") {
      setTimeout(() => { t.innerHTML = ""; }, 7000);
    }
    if (window.tabler && window.tabler.init) window.tabler.init(t);
  });
  document.addEventListener("hidden.bs.modal", (e) => {
    if (e.target.id === "modale") document.getElementById("modale-contenu").innerHTML = "";
  });
  document.body.addEventListener("fermer-modale", () => { const m = modale(); if (m) m.hide(); });

  document.addEventListener("click", (e) => {
    const t = e.target;
    if (t.closest("[data-fermer]")) { const m = modale(); if (m) m.hide(); }
    const b = t.closest("[data-port]");
    if (b) {
      e.preventDefault();
      const input = document.getElementById(b.dataset.cible || "port");
      if (input) { input.value = b.dataset.port; input.focus(); }
      document.querySelectorAll("[data-port].choisi").forEach((x) => x.classList.remove("choisi"));
      b.classList.add("choisi");
    }
    const c = t.closest("[data-copier]");
    if (c) {
      const el = document.getElementById(c.dataset.copier);
      if (el && navigator.clipboard) navigator.clipboard.writeText(el.textContent.trim()).then(() => { c.textContent = "Copié"; });
    }
  });

  // Affiche ou masque des blocs selon la valeur d'un champ : data-montrer="nom=valeur1|valeur2"
  function maj() {
    document.querySelectorAll("[data-montrer]").forEach((el) => {
      const [nom, vals] = el.dataset.montrer.split("=");
      const champ = document.querySelector(`[name="${nom}"]:checked`) || document.querySelector(`select[name="${nom}"]`) || document.querySelector(`[name="${nom}"]`);
      const v = champ ? (champ.type === "checkbox" ? (champ.checked ? "on" : "") : champ.value) : "";
      el.hidden = !vals.split("|").includes(v);
    });
  }
  document.addEventListener("change", maj);
  document.addEventListener("htmx:afterSettle", maj);
  maj();

  // Messages de confirmation : disparition automatique
  document.querySelectorAll(".alert[data-auto]").forEach((f) => setTimeout(() => f.remove(), 8000));
})();
