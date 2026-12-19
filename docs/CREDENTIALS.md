# Credentials

All secrets (API keys, logins, sessions) live in the **encrypted vault**
(`vault/`, git-ignored). `.env` only holds runtime settings; `.env.example` names
variables but never carries values. Secrets are **never** put in an agent message
— agents exchange a reference (`vault:<key>`).

## Source API keys: the vault → env bridge

Connectors read their key from the environment variable declared by the
descriptor (`config/sources/<id>.yaml`, field `key_env`, e.g.
`EUROPEANA_API_KEY`). The **browser agent** obtains the key and stores it in the
vault under the **lowercased name**:

```
remember("europeana_api_key", "<value>")     # browser agent tool (real tool)
```

The `remember` tool refuses the reserved keys (`github_token`,
`opencode_api_key`, `openrouter_api_key`): only the operator sets those.

At startup, `Engine` runs `export_vault_secrets()`
(`src/mnemosyne/secrets.py`): for every descriptor with a `key_env`, the matching
vault secret (`<key_env>.lower()`, or the exact name) is exported to
`os.environ`. Operator-provided env vars always win — a value set in `.env` is
never overridden.

Manual equivalent:

```bash
mnemosyne vault set europeana_api_key "<value>"
```

The bridge runs at every `Engine` construction (CLI, API, heartbeat), so a key
stored by the browser agent is picked up on the next run without rebuilding or
editing `.env`.

## Other secrets

| Vault key          | Used by                          |
|--------------------|----------------------------------|
| `github_token`     | coder agent (push + PR)          |
| `opencode_api_key` | LLM client (fallback)            |
| `openrouter_api_key` | keyword judge + web-lead triage (Perplexity Decider via OpenRouter) |
| `tinyfish_api_key` | TinySearch / TinyFetch (source and context retrieval) |
| `<source>_api_key` | connectors (via the bridge)      |

### OpenRouter (juge de mots-clés)

Le mode juge de `catalog_search` (`brief` + `keywords`) utilise l'API Decisions
d'OpenRouter (`perplexity/pplx-decider-v1.3:free`). La clé se lit dans
`OPENROUTER_API_KEY` (ou `openrouter_api_key`), puis dans le vault sous
`openrouter_api_key` :

```bash
mnemosyne vault set openrouter_api_key "<clé>"
```

Sans clé, `catalog_search` renvoie les résultats bruts avec un avertissement
et le Résolveur peut continuer. Le juge ne reçoit que du texte (descriptions),
jamais les images.

### TinyFish (recherche de sources et de contexte)

`source_search` et `web_research` utilisent **TinySearch** (résultats
structurés) et **TinyFetch** (markdown propre) quand la clé est disponible.
La clé se lit dans `TINYFISH_API_KEY` (ou `tinyfish_api_key`), puis dans le
vault sous `tinyfish_api_key` :

```bash
mnemosyne vault set tinyfish_api_key "<clé>"
```

Sans clé, les outils retombent sur Bing RSS + fetch simple, sans erreur.
Quotas gratuits TinyFish : 12 000 recherches/jour et 1 000 URLs/jour. Les
résultats restent des **pistes** : aucune image n'est téléchargée et
`probe_source` reste la preuve qu'un endpoint existe.

## Rules

- Never log a secret value. `export_vault_secrets()` logs only variable *names*.
- Vault writes go through `Vault.set()` (atomic write).
- If a source needs an account (email verification, captcha), the browser agent
  asks the operator via Telegram (`request_human`) instead of guessing.
