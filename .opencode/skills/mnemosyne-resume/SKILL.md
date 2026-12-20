---
name: mnemosyne-resume
description: Use when resuming work on the Mnemosyne project after context compaction or a new session, or when the user asks where the project/chantier stands. Points to the active design/plan, branches, decisions and working-tree constraints.
---

# Mnemosyne — reprise après compaction

Lis d’abord `AGENTS.md` (règles du dépôt) et le design/plan du chantier actif.

## Ordre des chantiers validé

1. **Recherche live d’images** — terminé, fusionné et poussé.
2. **Dialogue Résolveur ↔ Atelier** — terminé, fusionné et poussé (`7ae9da6`).
3. **Sessions navigateur/e-mail durables** — terminé, fusionné et poussé
   (`abc426a`), points différés de la revue finale soldés (`61e16c4`,
   1439 tests, `ruff` OK).

Optionnel / hors ordre : ranking des images par modèle de décision dans la
recherche publique (aujourd’hui purement lexical + date ; le modèle de décision
ne sert qu’au Résolveur sur les descriptions et au triage web).

## État courant (20/12/2026)

- `main` contient les chantiers 1, 2 et 3 ainsi que les points différés de la
  revue finale (`61e16c4`), poussé sur `origin/main`.
- Branche `browser-email-sessions` fusionnée puis supprimée ; worktree
  `/tmp/opencode/mnemosyne-browser-email` nettoyé.
- Dernière suite complète sur `main` : **1439 tests passés**, `ruff` OK. Pas de
  changement `web/` dans le chantier 3.
- Rétention mailbox : nettoyage explicite seulement (`delete_task_messages` /
  `delete_task_email_waits`) ; pas de purge automatique (décision produit).
- Le skill de reprise est la référence d’état ; ne pas rouvrir les décisions
  ci-dessous sans demande explicite.

## Chantier 1 — Recherche live (terminé)

- Design : `docs/superpowers/specs/2026-12-19-search-live-images-design.md`
- Plan : `docs/superpowers/plans/2026-12-19-search-live-images.md`

Décisions verrouillées :
- Flux progressif par source (`/search/stream` NDJSON), classement, images
  cassées compactes ; pas de pagination dans ce lot ; plafond global 60 ;
  délai par source 8 s ; limite par source 8 en multi-source.
- `search_ranking.py` et `resolver/ranking.py` partagent exactement les mêmes
  fonctions lexicales/date ; le Résolveur ajoute seulement le bonus
  `document_type`.
- Aucune copie/proxy/miroir d’image ; URLs officielles des institutions.
- Page Docker servie par `observatory` sur `http://127.0.0.1:8090/explorer`.
- `/search` et `/search/stream` gardent leur contrat public.

## Chantier 2 — Résolveur ↔ Atelier par l’état (terminé)

- Design : `docs/superpowers/specs/2026-12-19-resolver-atelier-design.md`
- Plan : `docs/superpowers/plans/2026-12-19-resolver-atelier.md`
- Exécution : subagent-driven ; revue finale et fix wave propres ; fusionné
  dans `main` (`7ae9da6`), poussé sur GitHub.

Ce qui est en place :
- Identité canonique dans les descripteurs (`aliases`, `profile_of`) résolue
  par `src/mnemosyne/source_identity.py` ; plus de table d’alias/suffixes ni
  de Jaccard ; `source_family.py` supprimé.
- Cycle de vie structuré des demandes de source
  (`src/mnemosyne/resolver/source_requests.py`) : `open`, `pr_open`, `added`,
  `covered`, `refused`, `no_access`, `abandoned`, `failed`, `cancelled` ;
  colonnes `tasks.outcome`, `tasks.pr_url`, `tasks.ready_at` ; migration
  `kv/source_requests_v2` qui ferme les anciennes demandes/missions legacy et
  réarme les résolutions.
- `catalog_search` rapporte un statut par source (`ok/empty/error/blocked/
  skipped/timeout`) avec erreurs nettoyées/tronquées ; une source en erreur
  n’est pas un trou de couverture.
- `request_source` exige `verification_query` et accepte `profile_of` avec
  `specialisation=true` + raison ; création mission+demande atomique.
- `finish_source` est l’outil de fin obligatoire des missions de source
  (agent codeur/navigateur) : issue structurée (`added` avec `pr_url` +
  `verification`, `covered` avec source canonique, `refused`, `no_access`,
  `abandoned`), PR uniquement pour `added` (dépôt GitHub configuré), aucun PR
  d’abandon.
- Transitions catalogue (`Catalog.sync()`) et GitHub (`refresh_pr_states` +
  job heartbeat `source_requests`), indépendantes de `resolver.enabled` ;
  CLI `mnemosyne resolve cancel-request <id> --reason TEXT`.
- `ask_operator` est un finish tool non bloquant pour les 3 agents : la tâche
  est garée (worker libre), les questions sont envoyées une par agent, la
  réponse réveille la tâche ; échec définitif de livraison réveille aussi.
- Board Observatoire structuré (issues, `pr_open` avec lien PR), prompts/docs
  alignés, anciens classifieurs texte supprimés.
- Migration : les demandes legacy `pending`/`running`/`review` sont
  `cancelled` avec preuve, `done` → `added`/`abandoned`, missions liées
  annulées.

## Chantier 3 — Sessions navigateur/e-mail durables (terminé)

- Design : `docs/superpowers/specs/2026-12-20-browser-email-sessions-design.md`
- Plan : `docs/superpowers/plans/2026-12-20-browser-email-sessions.md`

Statut : fusionné et poussé dans `main` (`abc426a`) ; points différés de la
revue finale soldés (`61e16c4`, 1439 tests, `ruff` OK). Branche et worktree
nettoyés.

Périmètre :
- sessions Chrome/CDP durables et supervisées, session unique
  (`src/mnemosyne/browser/session.py`, ex-`cookies.py` supprimé) ;
- envoi d’e-mails par l’agent navigateur (brouillon, approbation opérateur
  liée au hash, envoi attesté) ;
- `wait_for_email` / attente d’e-mail durable et reprise après crash ;
- interaction avec `src/mnemosyne/agents/browser_agent.py`,
  `src/mnemosyne/operator/telegram.py`, `src/mnemosyne/operator/models.py`,
  `src/mnemosyne/heartbeat/jobs.py`, `src/mnemosyne/db.py`,
  `src/mnemosyne/browser/`.
- Docs utiles : `docs/EMAIL-WAIT.md`, `docs/OPERATEUR-TELEGRAM.md`,
  `docs/CREDENTIALS.md`, `docs/VISION-ARCHIVIST.md`, `AGENTS.md`.

## Règles de méthode

- Utiliser `brainstorming` avant tout nouveau chantier ou changement de design.
- Utiliser `writing-plans` avant d’implémenter.
- Utiliser `subagent-driven-development` : implémenteur frais par tâche, revue
  de tâche fraîche, revue finale de branche.
- Utiliser `detect-rustines` pour les audits : distinguer rustine, workaround
  assumé, résilience légitime, dette et faux positif.
- Tests et `ruff` avant chaque commit. Ne pas déclarer terminé sans preuve.
- Ne jamais mettre de secrets dans un message ou un commit : vault ou `.env`.
- Ne pas faire `git reset --hard`, `git clean` ni `git stash` sans validation
  de l’opérateur.

## Commandes utiles

```bash
PYTHONPATH=src .venv/bin/pytest -q
.venv/bin/ruff check src tests harness/helpers
# recherche locale :
curl -sS --noproxy '*' 'http://127.0.0.1:8090/search?q=Citro%C3%ABn&limit=3'
```

## Modèles des sous-agents (décision opérateur 19/12)

- **Implémentation** : DeepSeek (`opencode-go/deepseek-v4.1-flash`).
- **Revue / re-revue** : modèle gratuit distinct, par défaut
  `opencode/subq-savant-1.4-free`. Ne jamais utiliser le même modèle pour
  exécuter et relire une tâche.
