// QuietHive — comportements de l'interface (sans script inline : CSP stricte)
(function () {
  "use strict";
  const csrf = () => (document.querySelector('meta[name="csrf"]') || {}).content || "";

  document.addEventListener("htmx:configRequest", (e) => {
    e.detail.headers["X-CSRF-Token"] = csrf();
  });

  // Modale unique : tout contenu chargé dans #modale-contenu ouvre la boîte de dialogue
  const modale = () => document.getElementById("modale");
  document.addEventListener("htmx:afterSwap", (e) => {
    if (e.detail.target && e.detail.target.id === "modale-contenu") {
      const d = modale();
      if (d && !d.open) d.showModal();
    }
    if (e.detail.target && e.detail.target.id === "toast") {
      setTimeout(() => { e.detail.target.innerHTML = ""; }, 6000);
    }
  });
  document.body.addEventListener("fermer-modale", () => { const d = modale(); if (d && d.open) d.close(); });
  document.addEventListener("click", (e) => {
    const t = e.target;
    if (t.matches("[data-fermer]")) { const d = t.closest("dialog"); if (d) d.close(); }
    if (t.closest && t.closest("[data-port]")) {
      const b = t.closest("[data-port]");
      const input = document.getElementById(b.dataset.cible || "port");
      if (input) { input.value = b.dataset.port; input.focus(); }
      document.querySelectorAll("[data-port].choisi").forEach((x) => x.classList.remove("choisi"));
      b.classList.add("choisi");
    }
    if (t.matches("[data-copier]")) {
      const el = document.getElementById(t.dataset.copier);
      if (el && navigator.clipboard) navigator.clipboard.writeText(el.textContent.trim()).then(() => { t.textContent = "Copié"; });
    }
  });
  const d = modale();
  if (d) d.addEventListener("click", (e) => { if (e.target === d) d.close(); });

  // Affiche ou masque des blocs selon la valeur d'un champ : data-montrer="nom=valeur"
  function maj() {
    document.querySelectorAll("[data-montrer]").forEach((el) => {
      const [nom, vals] = el.dataset.montrer.split("=");
      const champ = document.querySelector(`[name="${nom}"]:checked`) || document.querySelector(`select[name="${nom}"]`) || document.querySelector(`[name="${nom}"]`);
      let v = champ ? (champ.type === "checkbox" ? (champ.checked ? "on" : "") : champ.value) : "";
      el.hidden = !vals.split("|").includes(v);
    });
  }
  document.addEventListener("change", maj);
  document.addEventListener("htmx:afterSettle", maj);
  document.addEventListener("DOMContentLoaded", maj);

  // Toast serveur (messages flash) : disparition automatique
  document.querySelectorAll(".flash[data-auto]").forEach((f) => setTimeout(() => f.remove(), 8000));
})();
