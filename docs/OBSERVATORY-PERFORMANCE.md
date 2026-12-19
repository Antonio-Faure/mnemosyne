# Observatoire — budget de rendu et benchmark

> Mesure du 30/11/2026, Chrome local (CDP), un seul onglet, board `resolver`
> (97 cartes) et 96 résultats. Objectif : alléger le chargement, la mémoire et
> le calcul répété sans dégrader la lecture.

## Ce qui a changé

- **Vues à la demande** : `ResultsView` et le drawer de session sont chargés
  en `lazy` ; le board affiche un squelette pendant le chargement.
- **Board compact** : le client demande `?compact=1`, l'API omet la copie
  `cards` déjà présente dans chaque colonne.
- **Gzip** : middleware FastAPI (`minimum_size=1024`). `text/event-stream`
  reste exclu par Starlette, le tail SSE n'est pas bufferisé.
- **Sondage adaptatif** : board toutes les 12 s au repos, 4 s si une carte est
  en cours ; résultats toutes les 20 s. Une session terminée n'est plus
  sondée et n'ouvre plus de flux SSE.
- **Mémoïsation** : colonnes, cartes de board, cartes de résultats et blocs de
  conversation (`memo`). Un tick de board ne re-rend plus les 97 cartes.
- **Rendu hors écran** : `content-visibility: auto` sur les cartes de board et
  de résultats, avec une taille intrinsèque proche du réel (écart de hauteur
  < 3 %).
- **Effets** : entrée des colonnes et du drawer, lift au survol, anneau du
  point « direct », pop des pastilles d'outil, skeleton shimmer. Uniquement
  `transform`/`opacity`, désactivés par `prefers-reduced-motion`.

## Mesures

| Indicateur | Avant | Après |
| --- | ---: | ---: |
| Charge initiale board (JS + CSS + JSON) | ~371 Kio | ~81 Kio |
| JSON board (brut → gzip) | 135 373 o | 9 282 o |
| Requêtes board sur 13 s au repos | 3–4 | 1 |
| Session terminée : SSE / sondage | 1 flux, 2,5 req DB/s | 0 / 0 |
| Images chargées à l'ouverture des résultats | 42 | 0 |
| CPU idle board (15,6 s) | — | 95,6 % |
| CPU idle drawer (8,8 s) | — | 92,7 % |
| Heap board (froid) | — | 7,3 Mio |
| Heap drawer #529 | — | 12,9 Mio |
| Heap résultats (froid / après scroll complet) | — | 9,8 / 17,2 Mio |

- Lighthouse board : **accessibilité 100, best practices 100, SEO 100**.
- Une seule long task (59 ms) sur 13 s de board au repos.
- DOM : 2 438 nœuds sur le board, 1 103 dans le drawer, 4 032 sur les résultats.

## Reproduire

```bash
cd web && npm run build
curl -s -H 'Accept-Encoding: gzip' -o /dev/null -w '%{size_download}\n' \
  'http://127.0.0.1:8090/api/obs/tasks?board=resolver&compact=1'
```

Le bench navigateur (heap, CPU, long tasks) se fait avec les outils
`browser.heap.*`, `browser.cpu.*` et `performance.getEntriesByType` ; les
valeurs de heap sont des `selfBytes` de snapshot, pas des RSS. Les mesures
« froides » sont prises après un rechargement, avant d'ouvrir d'autres vues :
après plusieurs allers-retours, un snapshot inclut les objets en attente de
GC et surestime la mémoire réellement utile.
