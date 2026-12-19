---
name: mnemosyne-resume
description: Use when resuming work on the Mnemosyne project after context compaction or a new session, or when the user asks where the project/chantier stands. Points to the active design/plan, branch, ledger, decisions and working-tree constraints.
---

# Mnemosyne — reprise après compaction

Lis d’abord `AGENTS.md` (règles du dépôt) et le design/plan du chantier actif.

## Ordre des chantiers validé

1. **Recherche live d’images** — chantier en cours.
2. **Dialogue Résolveur ↔ Atelier** — compréhension des demandes de source,
   cycle de vie fiable, sans rustines.
3. **Sessions navigateur/e-mail durables** — cookies/connexion qui survivent,
   envoi d’e-mails et attente des réponses.

Ne pas commencer les chantiers 2 et 3 avant que le 1 soit terminé et validé.

## Chantier 1 — Recherche live

- Design approuvé :
  `docs/superpowers/specs/2026-12-19-search-live-images-design.md`
- Plan approuvé :
  `docs/superpowers/plans/2026-12-19-search-live-images.md`
- Exécution choisie par l’opérateur : **subagent-driven**.
- Branche de travail : `search-live-images`.
- Workspace/ledger :
  `.superpowers/sdd/2026-12-19-search-live-images/progress.md`
- Scripts subagent-driven :
  `/home/odin/.cache/opencode/npm/git-superpowers-0958a5557860/1797508590046/node_modules/superpowers/skills/subagent-driven-development/scripts/`
  (`task-brief`, `review-package`).

### Décisions à ne pas rouvrir

- Approche A : flux progressif par source, classement, images cassées compactes.
- Pas de pagination dans ce lot ; plafond global 60.
- Délai par source 8 s ; limite par source 8 en multi-source ; 60 en source unique.
- `search_ranking.py` et `resolver/ranking.py` partagent **exactement** les
  mêmes fonctions (`fold`, `tokens`, `query_years`, `lexical_score`,
  `rank_scored`). Le Résolveur ajoute seulement le bonus `document_type`.
- API : `/search` JSON compatible + `/search/stream` NDJSON. Le flux envoie
  des lots par source ; la page garde un top 60 glissant ; le `done` remplace
  par la liste finale classée et dédupliquée (meilleur score, priorité source,
  ID source).
- Aucune copie/proxy/miroir d’image. Les URLs restent celles des institutions.
- `Engine.search` reste inchangé pour le Résolveur.
- La recherche Docker est servie par `observatory` sur
  `http://127.0.0.1:8090/explorer` ; le port 8080 mort de `mnemosyne` est
  retiré du compose.

### État du working tree

Le dépôt contient beaucoup de changements non commités antérieurs (autres
chantiers). **Ne jamais faire `git reset --hard`, `git clean` ni `git stash`
sans validation.** Ne pas toucher aux fichiers hors tâche. Les commits des
sous-agents ne doivent contenir que les fichiers de leur tâche.

### Commandes utiles

```bash
PYTHONPATH=src .venv/bin/pytest -q
.venv/bin/ruff check src tests harness/helpers
# recherche locale :
curl -sS --noproxy '*' 'http://127.0.0.1:8090/search?q=Citro%C3%ABn&limit=3'
```

## Règles de méthode

- Utiliser `brainstorming` avant tout nouveau chantier ou changement de design.
- Utiliser `writing-plans` avant d’implémenter.
- Utiliser `subagent-driven-development` pour ce plan : un implémenteur frais
  par tâche, une revue de tâche fraîche, puis une revue finale de branche.
- Utiliser `detect-rustines` pour les audits : une rustine bloque/force/devine
  ou répare après coup ; un signal contextuel n’est pas une rustine.
- Le résolveur doit comprendre son travail (documents d’époque, trous de
  couverture, demande de source) — ne pas ajouter de garde-fous artificiels.
- Tests et `ruff` avant chaque commit. Ne pas déclarer terminé sans preuve.

## Modèles des sous-agents (décision opérateur 19/12)

- **Implémentation** : DeepSeek (`opencode-go/deepseek-v4.1-flash`).
- **Revue / re-revue** : modèle gratuit distinct, par défaut
  `opencode/subq-savant-1.4-free`. Ne jamais utiliser le même modèle pour
  exécuter et relire une tâche.
