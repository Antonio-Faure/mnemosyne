"""Configuration loading: YAML file + environment overrides."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

# Repository root = .../mnemosyne (config.py lives in src/mnemosyne/)
ROOT = Path(__file__).resolve().parents[2]

# Load .env so the CLI/API see the same secrets as the Docker containers.
load_dotenv(ROOT / ".env")


class AppConfig(BaseModel):
    data_dir: str = "data"
    vault_path: str = "vault/vault.enc"
    journal_dir: str = "journal"
    control_dir: str = "control"
    log_level: str = "INFO"


class ApiConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8080
    search_deadline_s: float = 8.0
    search_max_results: int = 60
    search_per_source_limit: int = 8


class HeartbeatConfig(BaseModel):
    tick_seconds: int = 15
    max_workers: int = 4
    #: disjoncteur anti-freeze pour les jobs MÉCANIQUES seulement — ils sont
    #: bornés en interne (httpx 30s/requête, boucles plafonnées), 1h est une
    #: large marge. Les sessions d'agent (kind=agency) sont exemptes dans
    #: scheduler._run_job: jugées sur le progrès, jamais sur une horloge.
    job_timeout_s: int = 3600
    stale_lock_s: int = 600


class WarmupPhase(BaseModel):
    until_day: int | None = None
    outbound_per_day: int = 0
    #: Read-only provider searches (meta API / discovery).
    search_per_day: int = 20000


class ReputationConfig(BaseModel):
    #: ISO date the agent's account was created; null => warmup disabled (trusted).
    account_created_at: str | None = None
    domain_min_interval_s: float = 1.0
    block_cooldown_s: int = 300
    warmup: list[WarmupPhase] = Field(
        default_factory=lambda: [
            WarmupPhase(until_day=3, outbound_per_day=0, search_per_day=1000),
            WarmupPhase(until_day=10, outbound_per_day=3, search_per_day=5000),
            WarmupPhase(until_day=None, outbound_per_day=20, search_per_day=50000),
        ]
    )


class ProviderConfig(BaseModel):
    base_url: str
    api_key_env: str | None = None
    model: str | None = None
    #: key used inside the opencode auth store (e.g. "opencode-go")
    auth_provider: str | None = None


class LlmConfig(BaseModel):
    default: str = "zen"
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)


class IdentityConfig(BaseModel):
    """Public identity disclosed in every email / contact form (transparency)."""

    #: the search engine (the project)
    name: str = "mnemosyne"
    #: the autonomous system that speaks and adds sources
    agent_name: str = "Archivist"
    purpose: str = "le moteur de recherche d'images d'archives"
    purpose_en: str = "the archive image search engine"
    repo_url: str = "https://github.com/Antonio-Faure/mnemosyne"
    agent_email: str | None = None
    language: str = "fr"


class AgentsConfig(BaseModel):
    """Stirrup agent loop settings (Archivist + warmup)."""

    max_turns: int = 400
    #: warmup sessions use the same reasoning model as everything else
    warmup_model: str = "deepseek-v4.1-flash"
    #: after this many turns, inject a "don't get stuck" tip into the agent's
    #: context, then repeat every `turn_tip_every` turns
    turn_tip_at: int = 75
    turn_tip_every: int = 50
    #: No wall-clock cap: a long mission that keeps making progress must run to
    #: completion, however long it takes. We only warn an agent that is *stuck*:
    #: no new distinct action for `stall_after_s` seconds, or `stall_repeat`
    #: identical actions in a row. Then, and only then, it is asked to stop and
    #: write a factual report of where it stands.
    stall_after_s: int = 900
    stall_repeat: int = 6
    #: Stirrup requires an explicit output ceiling; keep it high so reasoning
    #: models are never truncated (a small budget returns empty content).
    max_tokens: int = 32768
    context_window_tokens: int = 128000
    output_dir: str = "data/agent-runs"
    #: harness session recordings (~37 MB each, never pruned by the harness):
    #: keep the N most recent, delete the older ones at the start of a session.
    recordings_keep: int = 8
    #: warmup browsing: history/archive sites the agent wanders like a human
    warmup_sites: list[str] = Field(
        default_factory=lambda: [
            "https://gallica.bnf.fr/",
            "https://commons.wikimedia.org/wiki/Main_Page",
            "https://archive.org/",
            "https://www.europeana.eu/",
            "https://fr.wikipedia.org/wiki/Histoire_de_l%27industrie",
            "https://fr.wikipedia.org/wiki/P%C3%A9trole",
            "https://www.ina.fr/",
        ]
    )
    warmup_max_turns: int = 40
    #: Off by default: the agent captures on demand (`capture_screenshot`).
    #: An automatic capture at every browser step is wasteful and trips Zen's
    #: 30-images-per-request limit. Kept as an emergency knob: when true, a
    #: passive second harness run captures any step that produced none.
    force_vision: bool = False
    #: Zen refuses a request carrying more than 30 images; the browser session
    #: adds one screenshot per step, so every outgoing request keeps only the N
    #: most recent images (older ones become a text placeholder).
    max_request_images: int = 12
    #: automatic warmup scheduling (human-like)
    warmup_per_day_min: int = 1
    warmup_per_day_max: int = 2
    warmup_window_start: int = 8      # earliest local hour
    warmup_window_end: int = 23       # latest local hour
    warmup_session_min: float = 6.0   # minutes
    warmup_session_max: float = 12.0
    warmup_skip_probability: float = 0.2  # humans don't do it every time
    #: the mission cycle alternates warmups and SOURCE CONNEXION missions
    #: (registering on a portal, obtaining an API key, wiring the connector):
    #: expensive in LLM tokens, so it is OPT-IN. Off = warmups only; onboarding
    #: stays available, manually (`mnemosyne connect-next`, `mnemosyne agency`).
    auto_connect: bool = False


class DiscoveryConfig(BaseModel):
    """P3: autonomous discovery of new providers."""

    enabled: bool = True
    interval_s: int = 86400
    limit: int = 100


class DevConfig(BaseModel):
    """Self-extension: what the developer agent may write and how it integrates."""

    enabled: bool = True
    #: Master switch for SOURCE ONBOARDING: true = nothing onboards, automatic
    #: (discovery scan, connexion missions) or manual (`connect-next`, queued
    #: connect/connexion tasks). Lift it explicitly to resume.
    sources_freeze: bool = False
    branch_prefix: str = "agent/"
    base_branch: str = "main"
    github_repo: str = "Antonio-Faure/mnemosyne"
    #: git checkout the coder agent works on (default: the repo root). In Docker
    #: this is the mounted repo (e.g. /repo), so both agents live in one process.
    repo_path: str | None = None
    #: hard safety net, not a deadline: a connexion (read + connector + tests +
    #: PR) legitimately needs dozens of turns; the stall detector catches spins
    max_turns: int = 120
    #: tool output caps (chars/entries) — they live in the transcript forever
    read_max_chars: int = 3000
    list_max_entries: int = 60
    grep_max_chars: int = 2500
    fetch_max_chars: int = 3000
    #: optional cheaper model for the dev agent (null = the default LLM model)
    model: str | None = None
    #: only files under these prefixes may be written
    allow: list[str] = Field(
        default_factory=lambda: [
            "config/sources/",
            "src/mnemosyne/sources/",
            "tests/",
            "docs/",
        ]
    )
    #: never writable, even if under an allowed prefix (self-protection)
    deny: list[str] = Field(
        default_factory=lambda: [
            ".env",
            ".git/",
            ".github/",
            "agents/",
            "vault/",
            "data/",
            "journal/",
            "control/",
            "src/mnemosyne/heartbeat/",
            "src/mnemosyne/reputation/",
            "src/mnemosyne/agents/",
            "src/mnemosyne/dev/",
            "AGENTS.md",
            "docker-compose.yml",
            "Dockerfile",
            "pyproject.toml",
        ]
    )


class TelegramConfig(BaseModel):
    enabled: bool = False
    bot_token_env: str = "MNEMOSYNE_TELEGRAM_BOT_TOKEN"
    chat_id_env: str = "MNEMOSYNE_TELEGRAM_CHAT_ID"
    #: send "heartbeat online" on every restart (noisy during deploys)
    startup: bool = False


class NotifyConfig(BaseModel):
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)


class OperatorBotConfig(BaseModel):
    """One agent's Telegram bot for the operator channel (questions)."""

    bot_token_env: str
    #: env var holding the operator's chat id (used when `chat_id` is empty)
    chat_id_env: str = ""
    #: the operator's chat id — a bot cannot message anyone before /start
    chat_id: str = ""


class OperatorConfig(BaseModel):
    """Operator channel: agent questions as Telegram inline keyboards.

    Three bots (one per agent: coder, browser, resolver) so the operator always
    knows who is asking. Questions are delivered ONE AT A TIME: the next one is
    only sent after the previous answer. The token is read from the env var,
    then from the vault under the lowercased name (e.g.
    `mnemosyne_coder_bot_token`).
    """

    enabled: bool = False
    #: Telegram long-poll window in seconds; the request returns as soon as an
    #: update arrives, so this is only the idle ceiling (not the latency).
    poll_timeout_s: int = Field(default=25, ge=5, le=50)
    #: How often the sender loop looks for a queued question (seconds).
    send_interval_s: float = Field(default=2.0, ge=0.5, le=30)
    coder: OperatorBotConfig = Field(
        default_factory=lambda: OperatorBotConfig(
            bot_token_env="MNEMOSYNE_CODER_BOT_TOKEN",
            chat_id_env="MNEMOSYNE_CODER_CHAT_ID",
        )
    )
    browser: OperatorBotConfig = Field(
        default_factory=lambda: OperatorBotConfig(
            bot_token_env="MNEMOSYNE_BROWSER_BOT_TOKEN",
            chat_id_env="MNEMOSYNE_BROWSER_CHAT_ID",
        )
    )
    resolver: OperatorBotConfig = Field(
        default_factory=lambda: OperatorBotConfig(
            bot_token_env="MNEMOSYNE_RESOLVER_BOT_TOKEN",
            chat_id_env="MNEMOSYNE_RESOLVER_CHAT_ID",
        )
    )


class EmailConfig(BaseModel):
    """IMAP mailbox watched for the browser agent's ``wait_for_email`` tool.

    The watcher is deliberately keyless at the app level: credentials come from
    the environment (or the vault under the lowercased env name), never from
    ``config.yaml``. ``enabled: false`` keeps the heartbeat from opening a
    socket. ``watcher_ready()`` also requires the IMAP username to match
    ``identity.agent_email`` and refuses early otherwise.
    """

    enabled: bool = False
    imap_host: str = ""
    imap_port: int = 993
    imap_ssl: bool = True
    folder: str = "INBOX"
    poll_interval_s: int = 60
    lookback_days: int = 14
    max_body_chars: int = 4000
    username_env: str = "MNEMOSYNE_EMAIL_USER"
    password_env: str = "MNEMOSYNE_EMAIL_PASSWORD"


class ResolverConfig(BaseModel):
    """Adversarial sentence -> archive-image resolver (second permanent loop)."""

    #: Off by default: the resolver spends tokens and must be armed explicitly.
    enabled: bool = False
    model: str = "deepseek-v4.1-flash"
    max_turns: int = 120
    interval_s: int = 60
    #: Maximum catalog_search calls per resolution. 8 leaves room for
    #: 3 candidate actors x 2 period action terms + 2 diagnostic retries.
    max_catalog_searches: int = 8
    #: When the resolver has nothing to do, queue the next corpus sentence so
    #: the loop never needs a human to keep feeding it.
    auto_feed: bool = True
    #: Minimum image quality accepted by `record_illustration`.
    min_image_side: int = 240
    min_image_bytes: int = 8000
    #: Maximum bytes fetched when inspecting a candidate image / preview size.
    inspect_max_bytes: int = 8_000_000
    inspect_preview_max: int = 1280
    #: Maximum read-only previews per resolution (record_illustration excluded).
    max_previews: int = 5
    #: Perceptual duplicate threshold (dHash Hamming distance; 64-bit hash).
    duplicate_hash_distance: int = 6
    #: Keyword-presence judge (Perplexity Decider / OpenRouter Decisions API).
    #: The judge reads descriptions only, never images; the resolver still
    #: previews the top candidates visually.
    judge_enabled: bool = True
    #: Free slug; on HTTP 429 DecisionClient falls back to the paid base slug.
    judge_model: str = "perplexity/pplx-decider-v1.3:free"
    #: Live benchmark (18 candidates, 5 keywords): labels identical to batch 1,
    #: probability MAE ~0.005. Batch 10 keeps quality and halves the calls.
    judge_batch_size: int = 10
    judge_max_candidates: int = 200
    judge_top_k: int = 30
    judge_present_threshold: float = 0.70
    judge_absent_threshold: float = 0.30
    #: Settle exact normalized keyword presence in code; only missing keywords
    #: are sent to the decision model.
    judge_lexical_guard: bool = True
    judge_keyword_weight: float = 1.0
    judge_date_weight: float = 2.0
    judge_timeout_s: float = 60.0
    #: TinyFish TinySearch/TinyFetch (free tiers) for source and context
    #: retrieval; Bing RSS is the fallback when the key is absent or fails.
    tinyfish_enabled: bool = True
    tinyfish_timeout_s: float = 25.0
    #: Decision-model triage of web leads (sources and context). Only a
    #: high-confidence negative is dropped; uncertain leads are kept/marked.
    triage_enabled: bool = True
    triage_batch_size: int = 10
    triage_present_threshold: float = 0.70
    triage_absent_threshold: float = 0.30
    triage_min_keep: int = 3


class Config(BaseModel):
    app: AppConfig = Field(default_factory=AppConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    heartbeat: HeartbeatConfig = Field(default_factory=HeartbeatConfig)
    reputation: ReputationConfig = Field(default_factory=ReputationConfig)
    llm: LlmConfig = Field(default_factory=LlmConfig)
    identity: IdentityConfig = Field(default_factory=IdentityConfig)
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    dev: DevConfig = Field(default_factory=DevConfig)
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    operator: OperatorConfig = Field(default_factory=OperatorConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    resolver: ResolverConfig = Field(default_factory=ResolverConfig)
    sources_dir: str = "config/sources"

    #: absolute path to the repository root, set by the loader
    root: Path = ROOT

    @property
    def data_path(self) -> Path:
        return (self.root / self.app.data_dir).resolve()

    @property
    def vault_file(self) -> Path:
        return (self.root / self.app.vault_path).resolve()

    @property
    def journal_path(self) -> Path:
        return (self.root / self.app.journal_dir).resolve()

    @property
    def control_path(self) -> Path:
        return (self.root / self.app.control_dir).resolve()

    @property
    def sources_path(self) -> Path:
        return (self.root / self.sources_dir).resolve()

    def db_file(self) -> Path:
        return self.data_path / "mnemosyne.db"


def load_config(config_path: str | Path | None = None) -> Config:
    path = Path(
        config_path
        or os.environ.get("MNEMOSYNE_CONFIG", "")
        or (ROOT / "config" / "config.yaml")
    )
    raw: dict = {}
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = Config(**raw)
    cfg.root = ROOT

    # Environment overrides (paths / log level).
    if os.environ.get("MNEMOSYNE_DATA_DIR"):
        cfg.app.data_dir = os.environ["MNEMOSYNE_DATA_DIR"]
    if os.environ.get("MNEMOSYNE_VAULT_PATH"):
        cfg.app.vault_path = os.environ["MNEMOSYNE_VAULT_PATH"]
    if os.environ.get("MNEMOSYNE_LOG_LEVEL"):
        cfg.app.log_level = os.environ["MNEMOSYNE_LOG_LEVEL"]
    if os.environ.get("MNEMOSYNE_DEV_REPO"):
        cfg.dev.repo_path = os.environ["MNEMOSYNE_DEV_REPO"]
    return cfg


@lru_cache(maxsize=1)
def get_config() -> Config:
    return load_config()
