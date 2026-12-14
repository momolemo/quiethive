# Composants tiers servis par l'application

| Composant | Version | Licence | Source |
|---|---|---|---|
| Tabler (`tabler/`) | 1.8.1 | MIT | https://github.com/tabler/tabler |
| Tabler Icons, webfont (`tabler-icons/`) | 3.55.0 | MIT | https://github.com/tabler/tabler-icons |
| htmx (`../htmx.min.js`) | 2.0.4 | 0BSD | https://github.com/bigskysoftware/htmx |
| Swagger UI (`swagger-ui/`, page `/api/docs`) | 5.36.0 | Apache-2.0 | https://github.com/swagger-api/swagger-ui |

Mise à jour : `npm pack @tabler/core@<v> @tabler/icons-webfont@<v>`, puis copier `dist/css/tabler.min.css`,
`dist/js/tabler.min.js`, `dist/js/tabler-theme.min.js`, `dist/tabler-icons.min.css` et `dist/fonts/tabler-icons.*.woff2`.
Swagger UI : `npm pack swagger-ui-dist@<v>`, puis copier `swagger-ui-bundle.js`, `swagger-ui.css` et `LICENSE`
(`init.js` est propre à QuietHive).

Polices de la charte (`../marque/fonts/`) : Inter (Rasmus Andersson) et Space Grotesk (Florian Karsten),
SIL Open Font License 1.1 — https://openfontlicense.org
