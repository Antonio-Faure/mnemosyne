# Améliorer une UI et sa performance — MCP, skills et prompt

> Recherche du 04/12/2026, mise à jour avec les skills de critique UI.
> Objectif : reproduire la passe « effets soignés + budget réseau/CPU/mémoire
> + benchmark honnête » sur n’importe quelle application frontend.

## MCP utiles

| Besoin | Outil | Pourquoi |
| --- | --- | --- |
| Navigateur réel, traces, CPU, heap, réseau, Lighthouse | [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) (officiel Chrome) | Le socle : `performance_start_trace`, heap snapshots, console, requêtes, audits. |
| Comprendre les re-renders React | [React DevTools for agents](https://react.dev/reference/dev-tools/react-devtools-cdt-mcp) (`react-devtools-cdt-mcp`, expérimental) | Arbre de composants, props, hooks, commits et temps de rendu. S’importe **avant React**, en dev uniquement. |
| Parcours, snapshots accessibilité, cross-browser | [Playwright MCP](https://playwright.dev/mcp/introduction) | Snapshots a11y déterministes, 70+ outils, tests de flux. Moins fort que Chrome DevTools pour les traces. |
| Audit Lighthouse détaillé | [Lighthouse MCP](https://github.com/danielsogl/lighthouse-mcp-server) (communautaire) | 13+ outils performance/a11y/SEO ; souvent redondant avec les audits intégrés à Chrome DevTools MCP. |
| WCAG / axe-core / clavier | [Axe MCP](https://www.deque.com/axe/mcp-server/) ou [mcp-accessibility-scanner](https://github.com/JustasMonkev/mcp-accessibility-scanner) | Audit axe, focus clavier, lecteur d’écran, texte espacé. |
| Designs Figma → code | [Figma MCP](https://developers.figma.com/docs/figma-mcp-server/) | Contexte de design, variables, assets, motion context. Inutile s’il n’y a pas de maquette. |
| Composants shadcn / registre | [shadcn MCP](https://ui.shadcn.com/docs/mcp) | Cherche et installe des composants du registre. Ne remplace pas un design system maison. |
| Composants React/Tailwind générés | [21st MCP](https://21st.dev/mcp) (ex-Magic MCP) | 12 000+ composants, recherche et génération depuis l’IDE. Clé API, surtout React/Tailwind. |
| Design system + écrans générés | [Stitch MCP](https://github.com/google-labs-code/stitch-skills) + [Stitch Skills](https://github.com/google-labs-code/stitch-skills) | Écrans et variantes depuis un prompt ou une image, avec tokens. Clé API Google. |
| Assets et déclinaisons | [Canva MCP](https://www.canva.dev/docs/apps/mcp/) | Visuels, bannières, exports. Utile pour les assets, pas pour critiquer une UI. |
| Histoire et tests de composants | [Storybook MCP](https://storybook.js.org/docs/ai/mcp/overview) | Docs, stories, tests de composants et a11y. Utile si Storybook existe déjà. |
| Docs de bibliothèques | [Context7](https://context7.com/) | Documentation à jour (déjà disponible ici). |

### Veille et inspiration

- **Firecrawl / Exa / Tavily** servent à collecter des références et des
  captures de vrais sites. Ce sont des outils de recherche, pas de critique :
  ils ne disent pas si une UI est bonne.
- **AI Website Cloner** n’est pas dans la stack par défaut : cloner un site
  pose des questions de droits et de conditions d’utilisation. À réserver à
  tes propres sites ou à un site pour lequel tu as une autorisation écrite.

### Stack minimale recommandée

1. **Chrome DevTools MCP** + ses skills (`chrome-devtools`, `a11y-debugging`,
   `debug-optimize-lcp`, `memory-leak-debugging`).
2. **React DevTools for agents** si l’app est en React.
3. **Playwright MCP** pour les parcours et les snapshots a11y.
4. **Critique UI** : `impeccable` + `jakubkrehel/skills` +
   `MengTo/audit-ai-design-slop` (2–3 skills maximum).
5. **Performance** : `web-quality-skills` + `react-best-practices`.
6. **Génération** (seulement pour une refonte ou du greenfield) : **un seul**
   de `UI/UX Pro Max`, `Taste Skill` ou `Hallmark`.
7. **Axe MCP**, **Figma MCP**, **Stitch MCP** ou **21st MCP** seulement si le
   besoin est réel.

Ne pas empiler 10 MCP : chaque serveur ajoute des schémas d’outils au contexte
et du bruit de décision. Même chose pour les skills : au-delà de 3, l’agent
choisit moins bien et le contexte coûte plus cher que le gain.

> Les chiffres de stars qui circulent sur X (« 158k », « 120k »…) mélangent
> étoiles, installs, vues et repos miroirs. Ils ne sont pas repris ici : ce qui
> compte est le **mode** (critique, génération, référence), la licence et la
> qualité des règles, pas le classement de popularité.

Dans l’environnement Mnemosyne actuel, les outils `browser` (heap, CPU,
trace, Lighthouse), les skills `impeccable`, `webapp-testing`, `browser` et
`context7` sont déjà disponibles. L’ajout externe le plus utile reste Chrome
DevTools MCP pour les traces détaillées, plus les skills de critique et de
performance ci-dessous.

### Installation OpenCode (exemple)

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "chrome-devtools": {
        "type": "local",
        "command": ["npx", "-y", "chrome-devtools-mcp@latest"]
      },
      "playwright": {
        "type": "local",
        "command": ["npx", "-y", "@playwright/mcp@latest"]
      }
    }
  }
}
```

Pour la mémoire approfondie, ajouter `--memoryDebugging=true` à
`chrome-devtools-mcp`. Pour React, installer `react-devtools-cdt-mcp` en
`devDependency` et importer `react-devtools-cdt-mcp/register` en tout premier.

## Skills utiles

| Skill | Type | Usage |
| --- | --- | --- |
| [Impeccable](https://github.com/pbakaus/impeccable) | Critique + polish | `critique`, `audit`, `polish`, `bolder`, `quieter`, `animate`, `harden`. Installé ici. |
| [Jakub Krehel Skills](https://github.com/jakubkrehel/skills) | Critique | `better-interface` (routeur), `better-layout`, `better-typography`, `better-colors`, `better-motion`, `better-accessibility`, `better-ui`, `better-writing` sont installés ici. `interface-review` est installé mais masqué (`disable-model-invocation`) : le charger explicitement par son ID. |
| [Audit AI Design Slop](https://github.com/MengTo/Skills/tree/main/agent-skills/ui/audit-ai-design-slop) | Critique anti-slop | Audit evidence-backed des clichés IA, avec plan de suppression avant refonte. Installé ici. |
| [Hallmark](https://github.com/Nutlope/hallmark) | Génération anti-slop | 48 thèmes, lint navigateur (Puppeteer) des motifs « AI slop ». Installé ici. `npx skills add nutlope/hallmark -g`. |
| [UI/UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) | Génération / direction | 80 styles UI, 194 règles, palettes, fonts. Excellent pour cadrer, trop lourd pour une simple critique. |
| [Taste Skill](https://github.com/Leonxlnx/taste-skill) | Génération / direction | Art direction, références visuelles, vérification navigateur. |
| [Web Quality Skills](https://github.com/addyosmani/web-quality-skills) | Performance / a11y | Performance, Core Web Vitals, accessibilité, SEO, audit mesuré. |
| [React Best Practices](https://github.com/vercel-labs/agent-skills/tree/main/skills/react-best-practices) | Performance React | 40+ règles React/Next, ordonnées par impact. `npx skills add vercel-labs/agent-skills`. |
| [Frontend Design](https://github.com/anthropics/skills/tree/main/skills/frontend-design) | Direction | Direction visuelle, éviter l’esthétique générique. |
| [Stitch Skills](https://github.com/google-labs-code/stitch-skills) | Génération | Skills Google pour le MCP Stitch : écrans, variantes, design system. |
| [Chrome DevTools skills](https://github.com/ChromeDevTools/chrome-devtools-mcp/tree/main/skills) | Perf / a11y | `a11y-debugging`, `debug-optimize-lcp`, `memory-leak-debugging`, CLI. |
| [Awesome DESIGN.md](https://github.com/VoltAgent/awesome-design-md) | Référence | Collection de `DESIGN.md` de vraies marques. À utiliser comme référence, jamais à copier sans droits. |
| `webapp-testing`, `browser` | Outils | Playwright local et pilotage du navigateur. Déjà ici. |

### Critique UI — le protocole qui marche

Les skills de **génération** (UI/UX Pro Max, Taste, Hallmark) donnent une
direction. Les skills de **critique** (Impeccable, Jakub, MengTo) évaluent
l’existant. Ne pas demander à un générateur de « critiquer » : il aura
tendance à justifier sa propre direction.

1. **Impeccable `critique`** sur 3 captures (desktop, tablette, mobile) :
   hiérarchie, densité, typographie, états, mouvement, cohérence.
2. **Jakub `interface-review`** sur le diff ou la branche : valeurs exactes
   (échelle typo, espacements, rayons, ombres, motion), pas d’impressions.
3. **MengTo `audit-ai-design-slop`** : preuves, sévérité, plan « removal
   first ». Il doit citer le sélecteur ou la capture, pas juste « ça fait IA ».
4. **Recoupement** avec Lighthouse/axe pour l’objectif (contraste, focus,
   clavier, CLS). Une opinion de design ne remplace pas une mesure.

Format de sortie attendu :

| Sévérité | Constat | Preuve (sélecteur/capture) | Correction | Effort |
| --- | --- | --- | --- | --- |
| Bloquant / Important / Polish | … | … | … | S / M / L |

### Checklist anti-slop

À vérifier avant de dire qu’une UI est « finie » :

- pas de gradient violet/bleu générique sans justification ;
- pas d’Inter partout par défaut ;
- pas d’« eyebrow » au-dessus de chaque titre ;
- pas de hero centré générique + trois cartes identiques ;
- pas de coins arrondis et d’ombres partout ;
- pas d’icônes emoji à la place d’un vrai set ;
- pas de glassmorphism décoratif ;
- pas de badges qui ne veulent rien dire ;
- pas de faux 3D ou de mockup flottant sans usage ;
- pas de texte gris faible sur fond crème ;
- pas d’animation infinie hors écran ;
- une seule action primaire par écran, un seul accent dominant.

## Sous-agents UI

Deux sous-agents en lecture seule, avec des skills séparés :

### `ui-direction` — génération

Fichier : `~/.config/opencode/agents/ui-direction.md`.

- **Rôle** : produire une direction artistique, des tokens et 2–3 variantes.
- **Bibliothèque lue** : `hallmark/SKILL.md` dans
  `~/.config/opencode/ui-skills/` uniquement.
- **Ce qu’il ne fait pas** : modifier le code, charger les skills de critique,
  copier un design de marque.

### `ui-critique` — critique

Fichier : `~/.config/opencode/agents/ui-critique.md`.

- **Rôle** : auditer un écran, un flux, une branche ou une capture et rendre
  un rapport classé avec preuves.
- **Bibliothèque lue** : `/home/odin/.config/opencode/ui-skills/`
  (`better-*`, `audit-ai-design-slop`, `impeccable`, `interface-review`).
- **Ce qu’il ne fait pas** : modifier le code, lire `hallmark`, proposer une
  refonte spéculative.

Lancement typique :

```text
Utilise le sous-agent ui-critique pour auditer l’écran Résultats.
Utilise le sous-agent ui-direction pour proposer deux variantes du board.
Ne modifie rien.
```

### État installé ici

- **Bibliothèque privée** : `~/.config/opencode/ui-skills/` —
  `better-interface`, tous les `better-*`, `audit-ai-design-slop`,
  `hallmark`, `impeccable`, `interface-review`.
- Ce dossier n’est **pas** un chemin de découverte OpenCode : aucun agent ne
  le voit dans sa liste de skills.
- `~/.config/opencode/agents/ui-direction.md` et `ui-critique.md` lisent les
  `SKILL.md` par chemin avec l’outil `read`.
- `DESIGN.md` à la racine : tokens et règles de l’Observatoire.

**Portée — triple verrou** :

1. Les fichiers sont hors de `~/.agents/skills/` et
   `~/.config/opencode/skills/` : aucune découverte automatique, aucun
   affichage dans la liste des skills installés.
2. `permissions` dans `~/.config/opencode/opencode.json` : `read` sur
   `/home/odin/.config/opencode/ui-skills/*` est refusé à `build` et aux
   agents génériques.
3. `ui-critique` et `ui-direction` ont une exception `read` sur ce dossier ;
   eux seuls peuvent lire la bibliothèque.

`interface-review` conserve `disable-model-invocation: true` : inutile hors
découverte, mais garde le fichier inerte si quelqu’un le remet un jour dans un
chemin global.

## Prompt générique

Copier, remplacer les `{{...}}`, puis lancer. Le prompt fonctionne pour React,
Vue, Svelte ou vanilla ; il est volontairement mesuré avant/après.

```text
# MISSION — Amélioration UI + performance mesurée

Tu es ingénieur frontend senior : design d’interface, accessibilité et
performance web. Tu travailles sur le dépôt {{REPO}}, stack {{STACK}},
application servie sur {{URL}}.

## Contexte à respecter
- Pages / flux à traiter : {{PAGES}}
- Design system, tokens, composants existants : {{DESIGN_SYSTEM}}
- Contraintes produit ou métier : {{CONTRAINTES}}
- Budgets cibles : {{BUDGETS}}
  (ex. LCP < 2,5 s, JS initial < 200 Ko gzip, 0 image auto-chargée,
   Lighthouse a11y/best-practices/SEO >= 95)
- Navigateur et fenêtre de référence : {{BROWSER}} / {{VIEWPORT}}
- Mode : {{MODE}} (`audit` = rapport seulement, `implement` = code + rapport)
- Commandes de vérification : {{COMMANDS}}
- Dépendance max acceptée : {{MAX_DEP_KB}} Ko gzip
- Règles du dépôt : lire AGENTS.md, CONTRIBUTING.md et les conventions
  locales ; elles priment sur ce prompt.

## Objectif
En une passe :
1. Rendre l’interface plus soignée, cohérente et lisible : hiérarchie,
   espacement, typographie, états, responsive, mouvement.
2. Réduire le coût réseau, CPU et mémoire mesuré, sans régression
   fonctionnelle, visuelle ou d’accessibilité.

## Règle d’or
- Mesurer avant de toucher au code. Chaque changement doit répondre à une
  mesure ou à un défaut visuel identifié.
- Aucun effet gratuit : chaque animation a une raison et un budget.
- Si une optimisation dégrade le scroll, la lisibilité ou l’accessibilité,
  tu la retires.
- Ne jamais inventer un chiffre. Si une mesure n’est pas fiable, tu le dis.

## Outils (si disponibles)
- Chrome DevTools MCP : traces, CPU, heap, réseau, console, Lighthouse.
- React DevTools for agents : re-renders et commits (dev uniquement).
- Playwright MCP : parcours, snapshots accessibilité, cross-browser.
- Axe MCP : WCAG, clavier, contrastes.
- Skills génération : UI/UX Pro Max, Taste, Hallmark (une seule à la fois).
- Skills critique : Impeccable, Jakub Krehel, Audit AI Design Slop.
- Skills perf : web-quality-skills, react-best-practices.
- Budget skills : 3 maximum par passe ; ne pas charger les trois
  générateurs en même temps.

## Phase 0 — Cadrage (lecture seule)
- Cartographie les pages, routes, composants lourds, dépendances et flux de
  données (polling, SSE/WebSocket, images, fonts).
- Repère le design system existant : couleurs, espacements, typo, rayons,
  ombres, durées d’animation. Ne pas introduire un second système.
- Si un `DESIGN.md` existe, le lire en premier ; sinon extraire les tokens
  depuis le code. Ne jamais copier un `DESIGN.md` de marque sans droits.
- Note les risques : contenu tiers, licences, données personnelles, secrets.

## Phase 1 — Baseline obligatoire
Conditions constantes : même navigateur, même viewport, même réseau, cache
vidé, 3 runs, médiane.

Pour chaque page/flow, relève :
- réseau : octets transférés/décodés, nombre de requêtes, gzip/brotli, cache ;
- chargement : TTFB, DCL, load, LCP, CLS, INP si mesurable ;
- runtime : long tasks, CPU profile (self time), heap snapshot, nœuds DOM ;
- UI : Lighthouse a11y / best-practices / SEO, erreurs console ;
- images : combien sont chargées sans action utilisateur ;
- flux : requêtes de polling par minute, connexions SSE/WebSocket ouvertes.

Écris la baseline dans PERF.md avant de modifier quoi que ce soit.

## Phase 2 — Audit UI (critique avant refonte)
- Charge **Impeccable `critique`** sur 3 captures : desktop, tablette,
  mobile. Il donne la hiérarchie, la densité, la typo, les états, le mouvement.
- Charge **Jakub `interface-review`** sur le diff/la branche pour les valeurs
  exactes : échelle typo, espacements, rayons, ombres, focus, motion.
- Charge **Audit AI Design Slop** pour les clichés IA : chaque constat doit
  citer un sélecteur ou une capture, pas une impression.
- Vérifie ensuite à la main :
  - hiérarchie, alignements, espacements (échelle 4/8), typographie ;
  - contraste, focus visible, hover/active/disabled/loading/empty/error ;
  - responsive à 3 largeurs ; pas de débordement horizontal ;
  - mouvement utile, court, cohérent ; pas d’animation infinie hors écran ;
  - cohérence avec le design system existant.
- Checklist anti-slop : gradient violet/bleu par défaut, Inter partout,
  eyebrow au-dessus de chaque titre, hero centré + trois cartes, coins
  arrondis et ombres partout, emoji à la place d’icônes, glassmorphism
  décoratif, badges vides de sens, faux 3D, texte gris faible, une seule
  action primaire par écran.
- Liste au maximum 10 constats, avec pour chacun : sévérité
  (bloquant / important / polish), preuve (sélecteur ou capture),
  correction proposée, effort S/M/L.
- Ne pas utiliser un skill de génération pour critiquer : il justifie sa
  propre direction. Un skill de critique ne remplace pas Lighthouse/axe.

## Phase 3 — Plan
Propose au maximum 7 changements, ordonnés par impact/effort. Pour chacun :
- le défaut ou la mesure qui le justifie ;
- le fichier/composant concerné ;
- le gain attendu (octets, ms, nœuds, accessibilité, lisibilité) ;
- le risque et le rollback.
Si le mode est AUDIT, arrête-toi ici et rends le rapport.

## Phase 4 — Implémentation
### Effets
- Animer uniquement transform et opacity ; jamais width/height/top/left.
- Durées 150–250 ms, easing cohérent, stagger <= 120 ms.
- Ne jamais laisser le contenu principal à opacity: 0 : un onglet en
  arrière-plan ou une animation throttlée ne doit pas afficher une page vide.
- `prefers-reduced-motion` respecté ; hover derrière `@media (hover: hover)`.
- Pas de librairie d’animation lourde si du CSS suffit.

### Réseau
- Supprimer les données dupliquées dans les réponses ; proposer un mode
  compact si l’API renvoie deux fois la même liste.
- Activer gzip/brotli, mais exclure explicitement `text/event-stream`.
- Découper les vues/route lourdes en lazy chunks ; précharger seulement ce
  qui est probable.
- Aucune image tierce chargée automatiquement : click-to-load + 
  `referrerPolicy="no-referrer"` si pertinent.
- Cache HTTP/ETag/304 quand le payload est stable.

### Runtime et mémoire
- Mémoïser uniquement les composants mesurés comme chauds ; callbacks stables.
- Éviter de re-trier/recalculer un tableau entier à chaque événement :
  append rapide quand l’ordre est déjà bon.
- Sondage adaptatif : rapide quand ça travaille, lent au repos ; pause quand
  l’onglet est caché.
- Fermer SSE/WebSocket/timers/listeners quand la session est terminée ou le
  composant démonté.
- `content-visibility: auto` seulement avec une taille intrinsèque calibrée ;
  tolérance < 3 % sur la hauteur de scroll. Ne pas l’utiliser sur un
  transcript à hauteurs très variables si cela provoque des sauts.
- Virtualiser seulement si le DOM dépasse réellement quelques milliers de
  nœuds ou si le scroll est mesuré comme dégradé.
- Pas de memoïsation globale « au cas où » : chaque memo doit être justifié.

### Accessibilité et qualité
- Nom accessible cohérent avec le texte visible ; pas de `aria-label`
  contradictoire.
- Contraste, focus, clavier, ordre de tabulation, `aria-pressed`/`expanded`.
- Plus petit diff possible ; pas de suppression de fonctionnalité.
- Pas de nouvelle dépendance > {{MAX_DEP_KB}} Ko gzip sans justification.

## Phase 5 — Vérification
- Build, lint, tests : {{COMMANDS}}.
- 3 viewports, clavier seul, reduced motion, console vide.
- Lighthouse : a11y et best-practices >= 95 (viser 100), SEO >= 95.
- Vérifier que le live (SSE/WebSocket) fonctionne toujours.
- Vérifier la stabilité du scroll et l’absence de CLS.
- Vérifier qu’aucune image tierce n’est chargée sans clic.

## Phase 6 — Benchmark après
Même protocole que la Phase 1. Tableau avant/après :
octets transférés, requêtes/13 s, CPU idle %, long tasks, heap, nœuds DOM,
Lighthouse, écart de hauteur de scroll.
- Médiane de 3 runs, conditions identiques.
- Ne pas publier un FPS mesuré dans un onglet occluded/background : Chrome
  throttles requestAnimationFrame, le chiffre serait faux.
- Distinguer lab (DevTools) et field (CrUX/RUM) ; dire ce qui n’a pas bougé.

## Livrables
1. Résumé des changements, fichier par fichier, avec la raison.
2. Tableau baseline / après.
3. Captures avant/après (desktop + mobile).
4. PERF.md : protocole, chiffres, limites, commandes.
5. Tests/build exécutés et résultat.
6. Rollback : quoi annuler si régression.

## Interdits
- Pas de refonte non demandée, pas de suppression de fonctionnalité.
- Pas de dépendance lourde, pas de framework UI imposé.
- Pas de secrets, pas de données personnelles, pas de contournement de
  licence ou de blocage.
- Pas de gzip sur SSE, pas de `aria-label` incohérent, pas d’animation
  d’opacité sur le contenu principal.
- Pas de chiffre inventé, pas de « ça devrait être plus rapide ».

## Critères d’acceptation
- Aucun test, build ou lint cassé.
- Aucune régression visuelle, clavier, mobile ou reduced-motion.
- A11y et best-practices >= 95, console propre.
- Les métriques ciblées s’améliorent, ou restent stables avec justification.
- PERF.md permet à un autre agent de reproduire les mesures.

Commence par les Phases 0 et 1. Montre la baseline et le plan avant
d’implémenter.
```

## Variante courte

```text
Améliore l’UI et la performance de {{URL}} ({{STACK}}) sans régression.
Mesure d’abord : réseau, long tasks, CPU, heap, nœuds DOM, Lighthouse.
Critique l’UI avec 2–3 skills max : Impeccable critique, Jakub
interface-review, Audit AI Design Slop. Chaque constat doit citer une preuve
(sélecteur ou capture), une sévérité et un effort. Chasse les clichés IA
(gradient violet, Inter partout, hero centré + trois cartes, ombres et
arrondis partout, badges vides).
Implémente au maximum 7 changements justifiés : effets en transform/opacity
uniquement, reduced-motion, lazy views, payload compact, gzip hors SSE,
sondage adaptatif, mémoïsation ciblée, content-visibility calibré, images
click-to-load. Vérifie clavier, 3 viewports, console, build et tests.
Livre un tableau avant/après avec le même protocole et les mêmes limites.
```
