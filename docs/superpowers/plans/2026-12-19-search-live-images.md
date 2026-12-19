# Recherche live d’images — plan d’implémentation

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rendre la recherche publique rapide, classée et fiable : premiers résultats en moins de 2 s, sources lentes coupées à 8 s, résultats classés, images cassées remplacées par une ligne compacte.

**Architecture:** On ajoute un flux `Engine.search_stream` qui interroge les sources en parallèle et émet chaque lot dès qu’il arrive ; l’API expose ce flux en NDJSON et garde `/search` en JSON. Un classement lexical unique est partagé avec le Résolveur ; la page `/explorer` consomme le flux et garde un top 60 glissant.

**Tech Stack:** Python, FastAPI, asyncio, httpx, vanilla JS, pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-19-search-live-images-design.md`

## Global Constraints

- Aucune copie, proxy, miroir ou ré-hébergement d’image : les URLs restent celles des institutions.
- Pas de pagination ni de curseur dans ce premier lot.
- `Engine.search(...)` reste inchangé pour le Résolveur et les appelants existants.
- `search_ranking.py` et `resolver/ranking.py` partagent **exactement les mêmes fonctions** de classement lexical et de date ; le Résolveur ajoute seulement son bonus `document_type`.
- Valeurs par défaut : délai par source **8 s**, plafond global **60**, limite par source en multi-source **8**.
- La page publique de recherche Docker est servie par `observatory` sur **8090** ; le port `8080` mort de `mnemosyne` est retiré du compose.
- Tous les tests et `ruff check src tests harness/helpers` passent avant chaque commit.

## Review Focus

- Une source ne répond jamais : elle doit être coupée au délai, la recherche doit finir et la page ne doit pas rester bloquée.
- Deux recherches successives : la première réponse en cours doit être ignorée/annulée, sans mélanger ses résultats avec la seconde.
- Toutes les sources échouent ou la requête ne contient que des mots vides : réponse vide propre, pas d’erreur ni de blocage.
- Le même document servi par deux sources : au `done`, une seule carte reste, avec un gagnant déterministe.
- Une image répond 403 ou renvoie du HTML : après erreur de chargement, la carte devient une ligne compacte avec lien source, sans cadre vide.

---

### Task 1: Classement lexical partagé

**Files:**
- Create: `src/mnemosyne/search_ranking.py`
- Modify: `src/mnemosyne/resolver/ranking.py`
- Create: `tests/test_search_ranking.py`

**Interfaces:**
- Consumes: `mnemosyne.models.Asset`.
- Produces:
  - `fold(text: str) -> str`
  - `tokens(text: str) -> set[str]`
  - `query_years(query: str) -> list[int]`
  - `lexical_score(query: str, asset: Asset, *, date_from: int | None = None, date_to: int | None = None) -> float`
  - `rank_scored(query: str, assets: list[Asset], limit: int | None = None, *, date_from: int | None = None, date_to: int | None = None) -> list[tuple[Asset, float]]`
  - `rank(query: str, assets: list[Asset], limit: int | None = None, *, date_from: int | None = None, date_to: int | None = None) -> list[Asset]`
- `resolver/ranking.py` ré-exporte `fold`, `tokens`, `query_years`, `lexical_score` et définit `score`/`rank` avec le bonus `document_type` existant (`+0.5`).
- Le score retourné par `lexical_score` est un float non arrondi ; `resolver.score` arrondit à 4 décimales après le bonus, comme aujourd’hui.

- [ ] **Step 1: Écrire les tests du module partagé**

Dans `tests/test_search_ranking.py`, écrire :

```python
from mnemosyne import search_ranking
from mnemosyne.models import Asset
from mnemosyne.resolver import ranking as resolver_ranking


def _asset(title, *, year=None, creator=None, description="", source="gallica"):
    return Asset.build(
        source,
        title.lower().replace(" ", "-"),
        title=title,
        year=year,
        creator=creator,
        description=description,
        image_url="https://example.org/i.jpg",
    )


def test_ranking_functions_are_shared_with_resolver():
    assert resolver_ranking.fold is search_ranking.fold
    assert resolver_ranking.tokens is search_ranking.tokens
    assert resolver_ranking.query_years is search_ranking.query_years
    assert resolver_ranking.lexical_score is search_ranking.lexical_score


def test_lexical_score_rewards_title_and_exact_year():
    title_match = _asset("Citroën traction avant 1934", year=1934)
    description_match = _asset("Voiture", description="Citroën traction avant 1934", year=1934)
    assert search_ranking.lexical_score("Citroën traction 1934", title_match) > search_ranking.lexical_score(
        "Citroën traction 1934", description_match
    )
    exact = _asset("Usine Citroën", year=1934)
    off_window = _asset("Usine Citroën", year=1950)
    assert search_ranking.lexical_score(
        "usine", exact, date_from=1934, date_to=1934
    ) > search_ranking.lexical_score("usine", off_window, date_from=1934, date_to=1934)


def test_rank_scored_returns_best_first_with_scores():
    weak = _asset("Paysage de Tahiti", year=1964)
    strong = _asset("Citroën traction avant", year=1934)
    scored = search_ranking.rank_scored("Citroën 1934", [weak, strong])
    assert [asset.id for asset, _ in scored] == [strong.id, weak.id]
    assert scored[0][1] > scored[1][1]


def test_empty_query_keeps_catalog_order():
    first = _asset("Puits de Lacq", source="a")
    second = _asset("Raffinerie", source="b")
    assert search_ranking.rank("", [first, second]) == [first, second]
```

- [ ] **Step 2: Lancer le test pour le voir échouer**

Run: `PYTHONPATH=src .venv/bin/pytest tests/test_search_ranking.py -q`
Expected: FAIL avec `ModuleNotFoundError: No module named 'mnemosyne.search_ranking'`.

- [ ] **Step 3: Déplacer les primitives communes dans `src/mnemosyne/search_ranking.py`**

Créer le module avec les constantes et fonctions lexicales actuelles de
`resolver/ranking.py` (`_WORD`, `_YEAR`, `_STOP`, `_CLOSE_YEARS`, `_FAR_YEARS`,
`fold`, `tokens`, `query_years`, `_title_tokens`, `_record_tokens`), puis :

- `lexical_score(query, asset, *, date_from=None, date_to=None) -> float` :
  tout le calcul actuel de `score` **hors** bonus `document_type`, sans arrondi.
- `rank_scored(...)` : trie par `(-score, index_origine)` et retourne
  `(asset, score)` ; `limit` coupe après tri.
- `rank(...)` : retourne les assets de `rank_scored`.

Réécrire `src/mnemosyne/resolver/ranking.py` pour importer et ré-exporter
`fold`, `tokens`, `query_years`, `lexical_score`, puis définir :

- `score(query, asset, *, date_from=None, date_to=None, document_type="any")`
  = `round(lexical_score(...) + (0.5 si document_type correspond à infer_document_type(asset) sinon 0), 4)`.
- `rank(...)` avec la même signature et le même ordre que `rank_scored` en
  appliquant `score`.

- [ ] **Step 4: Vérifier les tests partagés et ceux du Résolveur**

Run: `PYTHONPATH=src .venv/bin/pytest tests/test_search_ranking.py tests/test_resolver_ranking.py -q`
Expected: PASS, aucun test Résolveur modifié.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/search_ranking.py src/mnemosyne/resolver/ranking.py tests/test_search_ranking.py
git commit -m "refactor: partager le classement lexical entre recherche et résolveur"
```

---

### Task 2: Flux de recherche dans le moteur

**Files:**
- Modify: `src/mnemosyne/config.py`
- Modify: `config/config.yaml`
- Modify: `src/mnemosyne/engine.py`
- Create: `tests/test_search_stream.py`

**Interfaces:**
- `ApiConfig` ajoute : `search_deadline_s: float = 8.0`, `search_max_results: int = 60`, `search_per_source_limit: int = 8`.
- `Engine.search_stream(self, query: str, source_ids: list[str] | None = None, limit: int = 60, *, date_from: int | None = None, date_to: int | None = None, deadline_s: float | None = None) -> AsyncIterator[dict[str, Any]]`
  produit :
  - `{"type": "batch", "source_id": str, "assets": list[Asset], "elapsed_ms": int}`
  - `{"type": "done", "assets": list[Asset], "timed_out_sources": list[str], "elapsed_ms": int}`
- `limit` est le plafond global demandé ; en multi-source, la limite envoyée à chaque connecteur est `min(limit, config.api.search_per_source_limit)`. En source unique, c’est `limit`.
- `deadline_s=None` utilise `config.api.search_deadline_s`.

- [ ] **Step 1: Écrire les tests du flux**

Dans `tests/test_search_stream.py`, créer deux sources dans `sources_dir` (`fast` et `slow`) et monkeypatcher `mnemosyne.engine.build_connector` :

```python
@pytest.mark.asyncio
async def test_search_stream_emits_fast_batch_before_deadline(config, sources_dir, monkeypatch):
    _add_source(sources_dir, "fast")
    _add_source(sources_dir, "slow")

    class Source(Connector):
        async def search(self, query, limit=20, **filters):
            if self.id == "slow":
                await asyncio.sleep(0.2)
            return [Asset.build(self.id, "1", title="Citroën traction", image_url="https://x/1.jpg")]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, h: Source(d, h))
    engine = Engine(config)
    engine.catalog.sync()
    try:
        events = [event async for event in engine.search_stream("Citroën", deadline_s=1.0)]
    finally:
        await engine.aclose()
    assert events[0]["type"] == "batch"
    assert events[0]["source_id"] == "fast"
    assert events[-1]["type"] == "done"
    assert events[-1]["timed_out_sources"] == []
    assert {a.source_id for a in events[-1]["assets"]} == {"fast", "slow"}


@pytest.mark.asyncio
async def test_search_stream_cancels_a_hung_source_at_deadline(config, sources_dir, monkeypatch):
    _add_source(sources_dir, "fast")
    _add_source(sources_dir, "hung")

    class Source(Connector):
        async def search(self, query, limit=20, **filters):
            if self.id == "hung":
                await asyncio.sleep(10)
                return []
            return [Asset.build(self.id, "1", title="Citroën", image_url="https://x/1.jpg")]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, h: Source(d, h))
    engine = Engine(config)
    engine.catalog.sync()
    try:
        events = [event async for event in engine.search_stream("Citroën", deadline_s=0.05)]
    finally:
        await engine.aclose()
    assert any(e["type"] == "batch" and e["source_id"] == "fast" for e in events)
    done = events[-1]
    assert done["type"] == "done"
    assert "hung" in done["timed_out_sources"]


@pytest.mark.asyncio
async def test_search_stream_uses_per_source_limit_in_multi_source(config, sources_dir, monkeypatch):
    config.api.search_per_source_limit = 2
    _add_source(sources_dir, "a")
    _add_source(sources_dir, "b")

    class Many(Connector):
        async def search(self, query, limit=20, **filters):
            return [
                Asset.build(self.id, str(i), title=f"Citroën {i}", image_url=f"https://x/{self.id}/{i}.jpg")
                for i in range(10)
            ]

    monkeypatch.setattr("mnemosyne.engine.build_connector", lambda d, h: Many(d, h))
    engine = Engine(config)
    engine.catalog.sync()
    try:
        events = [event async for event in engine.search_stream("Citroën", limit=60, deadline_s=1.0)]
    finally:
        await engine.aclose()
    assert all(len(e["assets"]) <= 2 for e in events if e["type"] == "batch")
    assert len(events[-1]["assets"]) == 4
```

- [ ] **Step 2: Lancer les tests pour les voir échouer**

Run: `PYTHONPATH=src .venv/bin/pytest tests/test_search_stream.py -q`
Expected: FAIL car `ApiConfig` n’a pas les champs et `Engine.search_stream` n’existe pas.

- [ ] **Step 3: Ajouter les trois champs de configuration**

Dans `src/mnemosyne/config.py`, ajouter à `ApiConfig` :

```python
search_deadline_s: float = 8.0
search_max_results: int = 60
search_per_source_limit: int = 8
```

Ajouter les mêmes valeurs sous `api:` dans `config/config.yaml`.

- [ ] **Step 4: Implémenter `Engine.search_stream` dans `src/mnemosyne/engine.py`**

Ajouter une méthode qui :

1. sélectionne les descriptors autorisés comme `search` (enabled, non flaggés, filtre `source_ids`) et les trie par `(-priority, id)` ;
2. calcule `per_source = limit` si un seul descriptor, sinon `min(limit, self.config.api.search_per_source_limit)` ;
3. lance une tâche `self._search_one(d, query, per_source, date_from=..., date_to=...)` par source ;
4. attend les tâches avec `asyncio.wait(..., return_when=FIRST_COMPLETED, timeout=remaining)` ; à chaque lot terminé, normalise les assets, filtre les `asset.id` déjà vus, et `yield` un événement `batch` avec `elapsed_ms` ;
5. à la fin du délai, annule les tâches restantes, les attend avec `return_exceptions=True`, et construit `timed_out_sources` avec leurs IDs ;
6. `yield` un événement `done` avec tous les assets uniques accumulés, `timed_out_sources`, `elapsed_ms`.

Ne pas modifier `Engine.search(...)`. Si les tests existants de `tests/test_engine.py` échouent, corriger uniquement la nouvelle méthode.

- [ ] **Step 5: Vérifier le flux et les tests moteur existants**

Run: `PYTHONPATH=src .venv/bin/pytest tests/test_search_stream.py tests/test_engine.py -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/mnemosyne/config.py config/config.yaml src/mnemosyne/engine.py tests/test_search_stream.py
git commit -m "feat: flux de recherche progressif avec délai par source"
```

---

### Task 3: API de recherche classée et flux NDJSON

**Files:**
- Modify: `src/mnemosyne/api/app.py`
- Create: `tests/test_search_api.py`

**Interfaces:**
- `GET /search` garde ses paramètres (`q`, `source`, `limit`, `year_from`, `year_to`, `license_contains`) et retourne :
  `{"query": str, "count": int, "results": [dict], "elapsed_ms": int, "timed_out_sources": list[str]}`.
  `limit` est un plafond global, borné par `api.search_max_results`.
- `GET /search/stream` retourne `application/x-ndjson` avec :
  - `{"type": "batch", "source_id": str, "results": [dict], "elapsed_ms": int}`
  - `{"type": "done", "query": str, "count": int, "results": [dict], "elapsed_ms": int, "timed_out_sources": list[str]}`
- Chaque résultat sérialisé = `_serialize(asset)` + `score` (float arrondi à 4) + `source_name` (str ou id).
- Classement final : filtre `year_from`/`year_to`/`license_contains`, score `lexical_score(query, asset, date_from=year_from, date_to=year_to)`, tri `(-score, priorité_source, source_id, asset.id)`, déduplication `dedup_across_sources` dans cet ordre, puis coupe à `limit`.
- Si `engine.search_stream` lève une erreur imprévue, `/search` retourne une erreur 500 JSON et `/search/stream` émet un `done` avec `results: []` et une liste `timed_out_sources: []` ; pas de blocage.

- [ ] **Step 1: Écrire les tests API avec un faux moteur**

Créer `tests/test_search_api.py` avec une classe `FakeEngine` exposant `config`, `catalog.list()` (descripteurs factices avec `id`, `name`, `priority`) et `search_stream(...)` async generator. Utiliser `monkeypatch.setattr(api_module, "get_config", lambda: config)` et `app.state.engine = fake` avant `TestClient(app)`. Écrire :

```python
def test_search_returns_ranked_global_limit_and_metadata(client_with_fake):
    response = client_with_fake.get("/search", params={"q": "Citroën", "limit": 2})
    assert response.status_code == 200
    data = response.json()
    assert data["count"] == 2
    assert [r["title"] for r in data["results"]] == ["Citroën traction avant", "Paysage"]
    assert all("score" in r and "source_name" in r for r in data["results"])
    assert data["timed_out_sources"] == ["slow"]


def test_search_stream_emits_ndjson_batch_and_done(client_with_fake):
    response = client_with_fake.get("/search/stream", params={"q": "Citroën"})
    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert lines[0]["type"] == "batch"
    assert lines[0]["results"][0]["source_name"]
    assert lines[-1]["type"] == "done"
    assert lines[-1]["count"] == len(lines[-1]["results"])


def test_search_dedups_same_work_deterministically(client_with_fake):
    data = client_with_fake.get("/search", params={"q": "Citroën"}).json()
    titles = [r["title"] for r in data["results"]]
    assert titles.count("Même usine") == 1
    assert next(r for r in data["results"] if r["title"] == "Même usine")["source_id"] == "fast"


def test_search_applies_year_and_license_filters(client_with_fake):
    data = client_with_fake.get(
        "/search", params={"q": "Citroën", "year_from": 1930, "year_to": 1935, "license_contains": "public"}
    ).json()
    assert data["results"]
    assert all(1930 <= r["year"] <= 1935 for r in data["results"])
    assert all("public" in (r["license"] or "").lower() for r in data["results"])
```

Le faux flux doit fournir au moins : un batch `fast` avec `Citroën traction avant` (score élevé), un batch `slow` avec `Paysage` et une copie `Même usine` de priorité moindre, puis un `done` avec `timed_out_sources=["slow"]` ; adapter les données pour que les assertions ci-dessus soient vraies.

- [ ] **Step 2: Lancer les tests pour les voir échouer**

Run: `PYTHONPATH=src .venv/bin/pytest tests/test_search_api.py -q`
Expected: FAIL car `/search/stream` n’existe pas et `/search` ne classe/plafonne pas globalement.

- [ ] **Step 3: Implémenter les helpers de classement et les endpoints**

Dans `src/mnemosyne/api/app.py` :

- déclarer `limit: Annotated[int | None, Query(ge=1, le=100)] = None` sur `/search` et `/search/stream` (le défaut effectif vient de `cfg.api.search_max_results`) ;
- ajouter `_result_payload(asset, *, query, source_name, year_from, year_to)` qui sérialise et ajoute `score` + `source_name` ;
- ajouter `_final_results(assets, *, query, year_from, year_to, license_contains, limit, source_names)` qui applique les filtres, score, trie, déduplique et coupe ;
- remplacer le corps de `/search` par la consommation de `engine.search_stream(..., deadline_s=cfg.api.search_deadline_s)` et le calcul final ;
- ajouter `/search/stream` en `StreamingResponse` media_type `application/x-ndjson`, en itérant le flux moteur et en sérialisant chaque ligne avec `json.dumps(..., ensure_ascii=False) + "\n"` ;
- résoudre `limit = min(limit or cfg.api.search_max_results, cfg.api.search_max_results)` ; passer `year_from`/`year_to` au moteur et les réappliquer côté API ;
- utiliser `normalize_title`/`dedup_across_sources` de `mnemosyne.normalize` pour la déduplication finale.

- [ ] **Step 4: Vérifier les tests API et non-régression**

Run: `PYTHONPATH=src .venv/bin/pytest tests/test_search_api.py tests/test_observatory.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/api/app.py tests/test_search_api.py
git commit -m "feat: API de recherche progressive classée en NDJSON"
```

---

### Task 4: Page de recherche progressive

**Files:**
- Modify: `web/search.html`
- Create: `tests/test_search_page.py`

**Interfaces:**
- La page appelle `GET /search/stream` avec `q`, `source`, `year_from`, `year_to`, `limit=60`.
- État JS : `MAX_RESULTS = 60`, `currentResults` (Map par `result.id`), `activeController` existant.
- `renderResults(data, elapsedMs, query, options)` affiche `data.results`/`data.count` ; `options.live` et `options.timedOutSources` contrôlent le texte d’état.
- En cas d’erreur d’image, `.result.is-broken .result-media { display: none; }` et la carte reste une ligne compacte avec titre, source et lien.

- [ ] **Step 1: Écrire un test statique de la page**

Créer `tests/test_search_page.py` :

```python
from pathlib import Path


def test_search_page_uses_the_stream_and_bounds_results():
    html = (Path(__file__).resolve().parents[1] / "web" / "search.html").read_text(encoding="utf-8")
    assert "/search/stream" in html
    assert "MAX_RESULTS = 60" in html
    assert "TextDecoder" in html
    assert "AbortController" in html
    assert ".result.is-broken .result-media { display: none; }" in html
```

- [ ] **Step 2: Lancer le test pour le voir échouer**

Run: `PYTHONPATH=src .venv/bin/pytest tests/test_search_page.py -q`
Expected: FAIL car la page utilise encore `/search?` et n’a pas `MAX_RESULTS`.

- [ ] **Step 3: Modifier `web/search.html`**

Modifier le script inline :

1. Déclarer `const MAX_RESULTS = 60;` et l’état courant (`currentResults`, `searchStarted`).
2. Dans `paramsFor`, remplacer les limites par source par `limit: String(MAX_RESULTS)` et conserver `source`, `year_from`, `year_to`.
3. Dans `runSearch`, remplacer `fetch('/search?...')` par `fetch('/search/stream?...')` avec `AbortController`; lire `response.body.getReader()` avec `TextDecoder` et un buffer de lignes ; parser chaque ligne JSON.
4. Sur `batch` : fusionner `results` par `id`, trier par `score` décroissant, couper à `MAX_RESULTS`, appeler `renderResults({count: currentResults.size, results}, elapsed, query, {live: true})`.
5. Sur `done` : remplacer `currentResults` par `data.results`, appeler `renderResults(data, data.elapsed_ms, query, {live: false, timedOutSources: data.timed_out_sources})`, arrêter l’état occupé.
6. Sur `AbortError`, ne rien afficher ; sur autre erreur, `showError()`.
7. Modifier `renderResults` pour accepter les options et afficher un texte d’état lisible (`recherche…`, puis `· N source(s) lente(s) sans réponse` si nécessaire) ; les cartes sont triées par score.
8. Ajouter la règle CSS `.result.is-broken .result-media { display: none; }` ; dans `resultCard`, garder le comportement `article.classList.add("is-broken")` sur erreur d’image et ne pas laisser de bouton média vide.

- [ ] **Step 4: Vérifier la syntaxe JS et le test statique**

Run:
```bash
python - <<'PY'
from pathlib import Path
import re
html = Path("web/search.html").read_text(encoding="utf-8")
scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.S)
Path("/tmp/search.js").write_text(scripts[-1], encoding="utf-8")
PY
node --check /tmp/search.js
PYTHONPATH=src .venv/bin/pytest tests/test_search_page.py -q
```
Expected: `node --check` silencieux et test PASS.

- [ ] **Step 5: Vérification manuelle du comportement**

Lancer `http://127.0.0.1:8090/explorer?q=Citroën` dans un navigateur. Vérifier : première carte en moins de 2 secondes, fin de recherche en moins de 10 secondes, au plus 60 cartes, aucune carte avec un cadre d’image vide, une carte dont l’image échoue reste lisible avec son lien source.

- [ ] **Step 6: Commit**

```bash
git add web/search.html tests/test_search_page.py
git commit -m "feat: page de recherche progressive avec images cassées compactes"
```

---

### Task 5: Clarifier le port de recherche et la documentation

**Files:**
- Modify: `docker-compose.yml`
- Modify: `README.md`
- Modify: `docs/RUNBOOK.md`

- [ ] **Step 1: Retirer le port mort de `mnemosyne`**

Dans `docker-compose.yml`, supprimer la ligne
`- "127.0.0.1:8080:8080"   # mnemosyne API (mnemosyne serve)` du service
`mnemosyne` ; laisser `observatory` sur `8090` et garder son commentaire
« API/search UI ».

- [ ] **Step 2: Mettre à jour la documentation**

Dans `README.md` et `docs/RUNBOOK.md` :

- distinguer `mnemosyne serve` lancé à la main (port 8080) de l’environnement
  Docker où la recherche est servie par `observatory` sur
  `http://127.0.0.1:8090/explorer` ;
- mentionner `/search/stream` et le comportement (premiers lots immédiats,
  délai par source 8 s, plafond 60).

- [ ] **Step 3: Vérifier la configuration Compose**

Run: `docker compose config -q`
Expected: exit code 0, aucune erreur.

- [ ] **Step 4: Commit**

```bash
git add docker-compose.yml README.md docs/RUNBOOK.md
git commit -m "docs: clarifier le port et les endpoints de recherche"
```

---

## Définition de terminé

- `tests/test_search_ranking.py`, `tests/test_search_stream.py`,
  `tests/test_search_api.py`, `tests/test_search_page.py` et la suite existante
  passent.
- `ruff check src tests harness/helpers` passe.
- Sur « Citroën », les premiers résultats arrivent en moins de 2 s et la
  recherche se termine en moins de 10 s dans le cas normal.
- Les résultats sont classés, plafonnés à 60, et les doublons entre agrégateurs
  sont dédupliqués au `done`.
- Aucune carte avec cadre d’image vide.
- La page Docker de recherche est accessible sur `http://127.0.0.1:8090/explorer`.
