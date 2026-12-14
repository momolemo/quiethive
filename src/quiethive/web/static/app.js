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
    // une modale qui a affiché un résultat (secret, création) recharge la page pour mettre la liste à jour
    if (e.target.querySelector("[data-recharger]")) { window.location.reload(); return; }
    if (e.target.id === "modale") document.getElementById("modale-contenu").innerHTML = "";
    const err = e.target.querySelector("[id$='-erreur']");
    if (err) err.innerHTML = "";
  });
  // Modales de formulaire : focus sur le premier champ
  document.addEventListener("shown.bs.modal", (e) => {
    const champ = e.target.querySelector("input:not([type=hidden]):not([readonly]), select, textarea");
    if (champ) champ.focus();
  });
  document.body.addEventListener("fermer-modale", () => { const m = modale(); if (m) m.hide(); });

  // Affiches QR : impression, rechargement de l'aperçu, cocher / décocher les salles
  document.addEventListener("click", (e) => {
    if (e.target.closest("[data-imprimer]")) { window.print(); return; }
    const c = e.target.closest("[data-cocher],[data-decocher]");
    if (c) {
      e.preventDefault();
      const nom = c.dataset.cocher || c.dataset.decocher;
      document.querySelectorAll(`input[type=checkbox][name="${nom}"]`).forEach((x) => { x.checked = "cocher" in c.dataset; });
    }
  });
  document.addEventListener("change", (e) => {
    if (e.target.matches("[data-soumettre]")) {
      // autre établissement : on repart de toutes ses salles
      e.target.form.querySelectorAll('input[name="salles"]').forEach((x) => x.remove());
      e.target.form.submit();
    }
  });

  // Connexion par l'ENT : la case « rester connecté » suit le lien du fournisseur
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-oidc]");
    const c = document.getElementById("souvenir");
    if (a && c && c.checked) { e.preventDefault(); window.location = a.getAttribute("href") + "?souvenir=1"; }
  });

  // Extinction proche : le titre de l'onglet le dit aussi (utile quand la page est en arrière-plan)
  const titre = document.title;
  const majTitre = () => {
    const n = document.querySelectorAll(".carte-bientot").length;
    document.title = n ? "⏳ Wi-Fi bientôt éteint · " + titre : titre;
  };
  document.addEventListener("htmx:afterSettle", majTitre);
  majTitre();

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
      if (!el) return;
      const v = "value" in el && el.tagName !== "BUTTON" ? el.value : el.textContent;
      if (el && navigator.clipboard) navigator.clipboard.writeText(v.trim()).then(() => { c.textContent = "Copié"; });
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
