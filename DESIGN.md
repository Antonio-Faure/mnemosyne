# DESIGN.md — Observatoire Mnemosyne

> Interface de supervision interne : dense, calme, lisible. Ce n’est **pas**
> une landing page marketing. Les skills de génération doivent d’abord
> respecter ce document, pas plaquer un thème générique.

## Direction

- **Papier chaud, encre sombre.** Fond crème, surfaces ivoire, texte brun
  presque noir, un seul accent bleu ciel.
- **Densité maîtrisée.** Beaucoup d’information, peu de décoration. Les
  bordures et les espacements font la hiérarchie, pas les ombres.
- **Mouvement discret.** On remarque l’état, pas l’animation.
- **Zéro slop.** Pas de gradient violet, pas d’Inter par défaut, pas de hero
  centré, pas de cartes partout, pas d’emoji-icônes, pas de glassmorphism.

## Tokens

### Surfaces

| Token | Valeur | Usage |
| --- | --- | --- |
| `ink-950` | `#f4eddf` | fond de page |
| `ink-900` | `#faf4e8` | panneau, drawer |
| `ink-850` | `#fffaf0` | carte, surface élevée |
| `ink-800` | `#efe4d2` | surface pressée, skeleton |
| `ink-750` | `#e7dac4` | surface secondaire |
| `ink-700` | `#d6c7ae` | bordure principale |
| `ink-600` | `#bfae93` | bordure forte, hover |

### Texte (échelle inversée)

| Token | Valeur | Usage |
| --- | --- | --- |
| `slate-100` | `#2b2620` | texte principal |
| `slate-200` | `#3a342c` | texte courant |
| `slate-300` | `#4d463c` | texte secondaire |
| `slate-400` | `#6f6557` | méta, légendes |
| `slate-600` | `#a49884` | désactivé |

### Accents

| Token | Valeur | Usage |
| --- | --- | --- |
| `sky-300` | `#0369a1` | liens, focus, actif |
| `sky-400` | `#0284c7` | anneau de focus |
| `emerald-300` | `#065f46` | succès, terminé |
| `amber-300` | `#92400e` | attente opérateur |
| `pink-300` | `#be185d` | attente de sources |
| `rose-300` | `#be123c` | erreur |
| `violet-300` | `#6d28d9` | accès / clé |

Un seul accent dominant par écran : **sky**. Les autres couleurs sont
sémantiques, jamais décoratives.

### Typographie

- Sans : `ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto…`
- Mono : `ui-monospace, SFMono-Regular, Menlo, Consolas…`
- Échelle : 10.5 / 11 / 11.5 / 12 / 12.5 / 13 / 14 / 15.5 px.
- Titres de carte : 13 px, `font-medium`, `line-height` serré.
- Méta : 11–11.5 px, `text-slate-400`.
- Pas de webfont propriétaire, pas de variable font décorative.

### Espacement, rayons, bordures

- Échelle 4/8 : 2, 4, 6, 8, 10, 12, 16, 20, 24 px.
- Rayons : `6px` (contrôles), `8px` (cartes), `12px` (panneaux), `9999px`
  (pastilles).
- Bordures : 1 px `ink-700/60` à `ink-700/80` ; 2 px d’accent en haut des
  colonnes uniquement.
- Ombres : presque rien. `shadow-sm` sur les surfaces, lift `0 14px 30px
  -24px rgba(60,45,20,.55)` au survol.

### Mouvement

- Durées : 150–250 ms ; easing `cubic-bezier(.22,.68,.32,1)`.
- Uniquement `transform` et `opacity` ; jamais `width`/`height`/`top`.
- Stagger ≤ 120 ms.
- Pas d’opacité 0 sur le contenu principal : un onglet en arrière-plan doit
  rester lisible.
- `prefers-reduced-motion` respecté ; hover derrière `@media (hover: hover)`.

## Composants

### Board

- 5 colonnes : En file, En cours, En attente, Terminé, Échec.
- Une colonne = `border-t-2` colorée, fond `ink-900/70`, en-tête compact.
- Cartes : `ink-850/95`, bordure `ink-700/80`, padding 12 px, rayon 8 px.
- Une carte montre : titre, sous-titre, verdict, agent, dépendances, id, temps.
- Hover : lift 1 px + bordure `sky-500/40`. Focus : anneau sky.

### Drawer de session

- Plein écran avec backdrop `stone-950/25` + blur.
- Panneau `ink-900`, rayon 12 px, ombre large.
- En-tête : titre, badges, agent, durée, état live.
- Conversation : largeur max 780 px, messages encadrés discrètement, outils
  en lignes compactes, tables de champs au clic.

### Résultats

- Galerie en colonnes CSS, cartes `ink-850/95`.
- Aucune image chargée automatiquement : bouton « Afficher l’image ».
- `referrerPolicy="no-referrer"` sur les images distantes.

### Navigation

- Segmented control : `Le Résolveur`, `L’Atelier`, `Résultats`.
- Actif : fond `sky-500/15`, texte `sky-200`, anneau `sky-500/25`, reflet
  inset clair.
- Inactif : `slate-400`, hover `ink-800`.

## Règles anti-slop

- Pas de gradient violet/bleu générique.
- Pas d’Inter par défaut.
- Pas d’« eyebrow » au-dessus de chaque titre.
- Pas de hero centré + trois cartes identiques.
- Pas de coins arrondis et d’ombres partout.
- Pas d’emoji à la place d’un vrai set d’icônes (Lucide).
- Pas de glassmorphism décoratif.
- Pas de badges vides de sens.
- Pas de faux 3D ni de mockup flottant.
- Pas de texte gris faible sur crème.
- Une seule action primaire par écran.

## Accessibilité et performance

- Contraste AA minimum ; focus visible `#0284c7`.
- Navigation clavier complète, `aria-pressed`/`aria-expanded` cohérents.
- Pas d’animation infinie hors écran.
- Pas d’image tierce chargée sans action.
- `content-visibility` seulement avec une taille intrinsèque calibrée.
- Pas de nouvelle dépendance lourde sans justification.

## Ce que la génération doit produire

Pour une refonte ou un nouvel écran :

1. lire ce fichier et les composants existants ;
2. proposer **une** direction, pas trois thèmes mélangés ;
3. donner des tokens exacts et 2–3 variantes réellement différentes ;
4. passer le résultat aux skills de critique (`better-interface`,
   `interface-review`, `audit-ai-design-slop`, `impeccable`) ;
5. mesurer avant/après avec Chrome DevTools MCP.

Si une proposition contredit ce document, elle doit expliquer pourquoi et
demander une validation humaine.
