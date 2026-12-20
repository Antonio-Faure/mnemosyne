"""Command-line entry point (`mnemosyne ...`)."""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime

from mnemosyne.config import get_config
from mnemosyne.engine import Engine
from mnemosyne.journal import Control, Journal
from mnemosyne.llm import LlmClient
from mnemosyne.logger import get_logger, set_level
from mnemosyne.notify import Notifier
from mnemosyne.vault import Vault, init_vault

log = get_logger("cli")


def _cmd_vault_init(args: argparse.Namespace) -> int:
    cfg = get_config()
    path = init_vault(cfg.vault_file, overwrite=args.force)
    print(f"vault ready: {path}")
    print("keep vault/vault.key secret (it is git-ignored).")
    return 0


def _cmd_vault_set(args: argparse.Namespace) -> int:
    cfg = get_config()
    vault = Vault(cfg.vault_file)
    vault.set(args.key, args.value)
    print(f"stored '{args.key}' in vault")
    return 0


def _cmd_vault_list(args: argparse.Namespace) -> int:
    cfg = get_config()
    vault = Vault(cfg.vault_file)
    for key in vault.keys():
        print(key)
    return 0


def _cmd_journal(args: argparse.Namespace) -> int:
    cfg = get_config()
    journal = Journal(cfg.journal_path)
    if getattr(args, "services", False):
        services = journal.list_services()
        if not services:
            print("(aucun journal de service)")
            return 0
        for service in services:
            print(service)
        return 0
    if getattr(args, "service", None):
        text = journal.read_service(args.service)
        if not text:
            print(f"(aucun journal pour le service '{args.service}')")
            return 0
        print(text)
        return 0
    if args.date:
        from datetime import date

        text = journal.read(date.fromisoformat(args.date))
    else:
        text = journal.read()
    if not text:
        print("(journal vide)")
        return 0
    print(text)
    return 0


def _cmd_say(args: argparse.Namespace) -> int:
    cfg = get_config()
    control = Control(cfg.control_path)
    control.post(args.message)
    print("message déposé dans control/inbox.md — il sera lu au prochain tick.")
    return 0


def _cmd_llm_test(args: argparse.Namespace) -> int:
    cfg = get_config()
    vault = Vault(cfg.vault_file) if cfg.vault_file.exists() else None
    client = LlmClient(cfg, session="mnemosyne-doctor", vault_get=vault.get if vault else None)
    print("auth:", client.describe())

    async def run() -> int:
        try:
            reply = await client.complete("Réponds uniquement par le mot: OK", temperature=0.0)
        except Exception as exc:  # noqa: BLE001
            print(f"LLM call failed: {exc}")
            return 1
        print("reply:", reply.strip()[:200] or "(vide)")
        print("usage:", client.last_usage or "(non fourni par le provider)")
        return 0

    return asyncio.run(run())


def _cmd_discover(args: argparse.Namespace) -> int:
    """Run provider discovery now and store the new candidates."""
    cfg = get_config()
    from mnemosyne.catalog import Catalog
    from mnemosyne.db import Database
    from mnemosyne.discovery import host_of, run_discovery

    db = Database(cfg.db_file())
    catalog = Catalog(cfg.sources_path, db)
    catalog.sync()
    known = {host_of(d.base_url) for d in catalog.list()}
    known.discard("")

    async def run() -> list:
        engine = Engine(cfg)
        try:
            return await run_discovery(engine.http, limit=args.limit)
        finally:
            await engine.aclose()

    records = asyncio.run(run())

    def is_known(host: str) -> bool:
        return any(host == k or host.endswith("." + k) or k.endswith("." + host) for k in known)

    fresh = [r for r in records if not is_known(r.host)]
    added = db.save_discoveries(fresh)
    total = db.count_discoveries()
    db.close()
    print(f"{len(records)} candidats trouvés, {added} nouveaux stockés (total {total})")
    for r in sorted(fresh, key=lambda x: x.item_count or 0, reverse=True)[: args.top]:
        print(f"  {r.item_count or '?':>7}  {r.host}  [{r.protocol}]")
    return 0


def _cmd_obs_backfill(args: argparse.Namespace) -> int:
    """Import existing tasks/jobs into the observatory (sessions + events)."""
    cfg = get_config()
    from mnemosyne.db import Database
    from mnemosyne.observatory.backfill import backfill

    db = Database(cfg.db_file())
    try:
        created = backfill(db, days=args.days)
    finally:
        db.close()
    print(
        f"observatoire : {created['tasks']} tâche(s), {created['jobs']} job(s), "
        f"{created['skipped']} déjà présent(s)"
    )
    return 0






def _cmd_agency(args: argparse.Namespace) -> int:
    """Run the coder/browser supervisor (part of Archivist)."""
    cfg = get_config()
    from mnemosyne.agents.supervisor import run_agency

    vault = Vault(cfg.vault_file) if cfg.vault_file.exists() else None
    result = asyncio.run(
        run_agency(
            cfg,
            args.task,
            start=args.to,
            journal=Journal(cfg.journal_path),
            vault_get=vault.get if vault else None,
        )
    )
    print(f"start: {result.start} | stop: {result.stop_reason}")
    if result.stop_reason == "agency_busy":
        print(
            "un run d'agent est deja en cours (bail) : la mission reste en file "
            "et sera servie par le pilote en cours, sans perte."
        )
    for turn in result.turns:
        summary = turn.get("finish") or turn.get("error") or ""
        print(f"  - {turn.get('agent')} (msg #{turn.get('message_id')}): {str(summary)[:160]}")
    return 0


#: how much of a stored note `mnemosyne messages` prints (the DB keeps 1000).
NOTE_DISPLAY_CHARS = 200


def _cmd_messages(args: argparse.Namespace) -> int:
    cfg = get_config()
    from mnemosyne.db import Database

    db = Database(cfg.db_file())
    messages = db.list_messages(status=args.status, limit=args.limit)
    db.close()
    for m in messages:
        print(
            f"#{m['id']:<4} {m['status']:<8} "
            f"{m['sender']} -> {m['recipient']}: {m['body'][:110]}"
        )
        # The note is the run's actual outcome (what was done, what is left, the
        # delivery link). Without it, the mailbox only showed the questions.
        note = (m.get("note") or "").replace("\n", " ").strip()
        if note:
            shown = note if len(note) <= NOTE_DISPLAY_CHARS else note[:NOTE_DISPLAY_CHARS] + "…"
            print(f"      -> {shown}")
    print(f"\n{len(messages)} message(s)")
    return 0


def _cmd_resolve_import_golden(args: argparse.Namespace) -> int:
    from mnemosyne.db import Database
    from mnemosyne.resolver import GoldenFileError, load_golden

    try:
        labels = load_golden(args.path)
    except GoldenFileError as exc:
        print(f"golden invalide : {exc}")
        return 1

    counts: dict[str, int] = {}
    for label in labels:
        counts[label.gold.status] = counts.get(label.gold.status, 0) + 1
    summary = ", ".join(f"{status}={n}" for status, n in sorted(counts.items()))
    print(f"{len(labels)} phrase(s) valide(s) : {summary}")

    if args.dry_run:
        print("dry-run : rien n'a été écrit")
        return 0

    cfg = get_config()
    db = Database(cfg.db_file())
    try:
        written = db.upsert_resolver_golden(labels)
        total = db.resolver_golden_count()
        stats = db.resolver_golden_stats()
    finally:
        db.close()
    print(f"importées : {written} ; total en base : {total}")
    print("statuts : " + ", ".join(f"{k}={v}" for k, v in sorted(stats.items())))
    return 0


def _cmd_resolve_stats(args: argparse.Namespace) -> int:
    from mnemosyne.db import Database

    cfg = get_config()
    db = Database(cfg.db_file())
    try:
        total = db.resolver_golden_count()
        stats = db.resolver_golden_stats()
        corpus = db.resolver_corpus_count()
    finally:
        db.close()
    print(f"corpus         : {corpus} phrase(s) à traiter")
    print(f"golden dataset : {total} phrase(s)")
    for status, count in sorted(stats.items()):
        print(f"  {status:<10} {count}")
    return 0


def _cmd_resolve_ingest(args: argparse.Namespace) -> int:
    from mnemosyne.db import Database
    from mnemosyne.resolver import CorpusFileError, load_corpus

    try:
        entries = load_corpus(args.path, prefix=args.prefix, min_words=args.min_words)
    except CorpusFileError as exc:
        print(f"corpus invalide : {exc}")
        return 1
    videos = {str((e.get("video") or {}).get("id") or "") for e in entries}
    print(
        f"{len(entries)} phrase(s) lues "
        f"({len(videos - {''})} vidéo(s), min_words={args.min_words})"
    )
    if args.dry_run:
        for entry in entries[:5]:
            print(f"  {entry['id']:<24} {entry['text'][:90]}")
        print("dry-run : rien n'a été écrit")
        return 0

    cfg = get_config()
    db = Database(cfg.db_file())
    try:
        written = db.upsert_resolver_corpus(entries)
        total = db.resolver_corpus_count()
    finally:
        db.close()
    print(f"importées : {written} ; corpus en base : {total}")
    return 0


def _cmd_resolve_enqueue(args: argparse.Namespace) -> int:
    from mnemosyne.db import Database
    from mnemosyne.resolver.queue import enqueue_sentence

    cfg = get_config()
    db = Database(cfg.db_file())
    try:
        task_id, reason = enqueue_sentence(db, args.segment_id)
    finally:
        db.close()
    if task_id is None:
        print(f"{args.segment_id} : {reason}")
        return 0 if "déjà en cours" in reason else 1
    print(f"tâche resolver #{task_id} en file pour {args.segment_id} ({reason})")
    return 0


def _cmd_resolve_context(args: argparse.Namespace) -> int:
    """Generate the stored global context card (summary/outline) per video."""
    from mnemosyne.db import Database
    from mnemosyne.resolver.context import generate_video_context

    cfg = get_config()
    db = Database(cfg.db_file())
    try:
        video_ids = [args.video] if args.video else db.list_resolver_video_ids()
        if not video_ids:
            print("aucune vidéo dans le corpus — importe d'abord un transcript")
            return 0
        for video_id in video_ids:
            existing = db.get_video_context(video_id)
            if existing and not args.force:
                print(
                    f"{video_id} : contexte déjà présent "
                    f"({len(existing['summary'])} caractères) — --force pour régénérer"
                )
                continue
            if args.dry_run:
                count = len(db.list_resolver_corpus_for_video(video_id))
                print(f"{video_id} : serait généré ({count} segments)")
                continue
            try:
                context = asyncio.run(
                    generate_video_context(cfg, db, video_id, force=args.force)
                )
            except Exception as exc:  # noqa: BLE001 - report and continue
                print(f"{video_id} : échec — {exc}")
                return 1
            print(
                f"{video_id} : résumé {len(context['summary'])} caractères, "
                f"{len(context['outline'])} parties"
            )
    finally:
        db.close()
    return 0


def _cmd_queue_add(args: argparse.Namespace) -> int:
    cfg = get_config()
    from mnemosyne.agents.supervisor import pick_agent
    from mnemosyne.db import Database

    db = Database(cfg.db_file())
    agent = args.agent or pick_agent(args.objective)
    task_id = db.enqueue_task(agent, args.objective, turn_cap=args.cap)
    db.close()
    cap_note = f", cap={args.cap} tours" if args.cap else ""
    print(f"tâche #{task_id} en file : départ={agent}{cap_note}")
    print("(la file est vidée par le job agency, une activation toutes les ~2 min)")
    return 0


def _cmd_queue_list(args: argparse.Namespace) -> int:
    cfg = get_config()
    from mnemosyne.db import Database

    db = Database(cfg.db_file())
    tasks = db.list_tasks(status=args.status)
    # Wait badges describe a parked *active* task; a terminal task with a
    # leftover pending child/message (never consumed by next_task) must not
    # look active. Mirrors the board's non-running filter.
    running = [t for t in tasks if str(t.get("status") or "") == "running"]
    waiting = {t["id"] for t in running if db.task_waiting_on_operator(t["id"])}
    approval_waiting = {
        t["id"]
        for t in running
        if any(
            ask.get("kind") == "email_approval"
            for ask in db.pending_asks_for(t["id"])
        )
    }
    email_waiting = {t["id"] for t in running if db.task_waiting_on_email(t["id"])}
    sources_waiting = {
        t["id"] for t in running if db.task_waiting_on_sources(t["id"])
    }
    message_waiting = {
        t["id"] for t in running if db.task_has_agent_message(t["id"])
    }
    db.close()
    for task in tasks:
        started = task.get("started_at") or ""
        objective = task["objective"][:80].replace(chr(10), " ")
        suffix = ""
        if task["id"] in waiting:
            if task["id"] in approval_waiting:
                suffix += "  ⏳ attend approbation e-mail"
            else:
                suffix += "  ⏳ attend ta réponse"
        if task["id"] in email_waiting:
            suffix += "  📧 attend un email"
        if task["id"] in sources_waiting:
            suffix += "  🧩 attend des sources"
        if task["id"] in message_waiting:
            suffix += "  ↻ reprise en attente"
        print(
            f"#{task['id']:<4} {task['status']:<10} départ={task['start_agent']:<7} "
            f"{started[:16]} {objective}{suffix}"
        )
        note = (task.get("note") or "").replace("\n", " ").strip()
        if note:
            print(f"      -> {note[:NOTE_DISPLAY_CHARS]}")
    print(f"\n{len(tasks)} tâche(s)")
    return 0


def _cmd_answer(args: argparse.Namespace) -> int:
    """Answer an agent's pending question from the CLI (Telegram fallback)."""
    cfg = get_config()
    from mnemosyne.db import Database
    from mnemosyne.operator.telegram import deliver_operator_answer

    db = Database(cfg.db_file())
    asks = [a for a in db.list_asks(status="pending") if a["task_id"] == args.task_id]
    if not asks:
        db.close()
        print(f"aucune question en attente pour la tâche #{args.task_id}")
        return 1
    ask = asks[0]
    result = deliver_operator_answer(db, ask["id"], args.text, via="cli")
    db.close()
    if result is None:
        print(
            f"question #{ask['id']} expirée ou tâche #{args.task_id} non active : "
            "réponse refusée"
        )
        return 1
    print(
        f"réponse envoyée à {ask['agent']} (tâche #{args.task_id}) — "
        "reprise au prochain tick (~2 min)"
    )
    return 0


def _cmd_queue_cancel(args: argparse.Namespace) -> int:
    cfg = get_config()
    from mnemosyne.agents.session_cache import drop_session_cache
    from mnemosyne.db import Database

    db = Database(cfg.db_file())
    task = db.get_task(args.task_id)
    if task is None:
        print(f"tâche #{args.task_id} inconnue")
        db.close()
        return 1
    if task["status"] in ("done", "failed", "review", "cancelled"):
        print(f"tâche #{args.task_id} déjà terminée ({task['status']})")
        db.close()
        return 1
    db.set_task_status(args.task_id, "cancelled", note="annulée par l'opérateur")
    drop_session_cache(cfg, task)
    from mnemosyne.agents.supervisor import _finalize_source_mission

    _finalize_source_mission(
        cfg, db, args.task_id, close_status="cancelled", note="annulée par l'opérateur"
    )
    db.close_task_children(args.task_id, reason="annulée par l'opérateur")
    db.delete_task_resolver_requests(args.task_id)
    db.close()
    print(f"tâche #{args.task_id} annulée (questions, attentes et envois fermés)")
    return 0


def _cmd_queue_cancel_wait(args: argparse.Namespace) -> int:
    """Cancel pending questions/waits of a running task and wake it."""
    cfg = get_config()
    from mnemosyne.db import Database

    db = Database(cfg.db_file())
    try:
        result = db.close_wait_children(
            args.task_id, reason=args.reason, via="operator"
        )
    except ValueError as exc:
        db.close()
        print(str(exc))
        return 1
    db.close()
    print(
        f"tâche #{args.task_id} : {result['asks']} question(s), "
        f"{result['waits']} attente(s), {result['sends']} envoi(s) annulés — "
        f"reprise par message système pour {result.get('agent')}"
    )
    return 0


def _cmd_resolve_cancel_request(args: argparse.Namespace) -> int:
    """Cancel an active source request from the CLI with proof and actor."""
    from mnemosyne.db import Database
    from mnemosyne.resolver.source_requests import cancel_request_with_status

    cfg = get_config()
    db = Database(cfg.db_file())
    try:
        cancelled = cancel_request_with_status(
            db,
            args.request_id,
            actor="operator",
            reason=args.reason,
        )
    finally:
        db.close()
    if cancelled is None:
        print(
            f"demande #{args.request_id} introuvable ou déjà terminale "
            "(seules les demandes open/pr_open peuvent être annulées)"
        )
        return 1
    resolver_task_id, armed = cancelled
    if armed:
        tail = f"résolution #{resolver_task_id} réarmée"
    else:
        tail = (
            f"résolution #{resolver_task_id} non réarmée "
            "(une autre demande de source est encore active)"
        )
    print(
        f"demande #{args.request_id} annulée par l'opérateur "
        f"(raison : {args.reason}) ; {tail}"
    )
    return 0


def _cmd_discoveries(args: argparse.Namespace) -> int:
    cfg = get_config()
    from mnemosyne.db import Database

    db = Database(cfg.db_file())
    records = db.list_discoveries(status=args.status)
    db.close()
    for r in records:
        print(f"{r.status:10} {r.item_count or '?':>8}  {r.host}")
    print(f"\n{len(records)} candidat(s)")
    return 0


def _cmd_connect_next(args: argparse.Namespace) -> int:
    """Connect the next discovered provider through the agent loop."""
    cfg = get_config()
    if cfg.dev.sources_freeze:
        print(
            "onboarding gelé (dev.sources_freeze: true) : aucune connexion de "
            "source ne sera lancée.\n"
            "Lever le gel : dev.sources_freeze: false dans config/config.yaml, "
            "puis redémarrer le service."
        )
        return 1
    from mnemosyne.agents.supervisor import run_agency
    from mnemosyne.catalog import Catalog
    from mnemosyne.db import Database
    from mnemosyne.discovery import host_of

    db = Database(cfg.db_file())
    pending = db.list_discoveries(status="new")
    if not pending:
        print("aucun candidat en attente de connexion")
        db.close()
        return 0

    # a stale "new" discovery from before its host was onboarded must not
    # produce a duplicate source (cf. digi_vatlib vs vatican): close every host
    # the catalog already covers and move on to the next candidate
    catalog = Catalog(cfg.sources_path, db)
    catalog.sync()
    known = {host_of(d.base_url) for d in catalog.list()}
    known.discard("")

    def is_known(host: str) -> bool:
        return any(
            host == k or host.endswith("." + k) or k.endswith("." + host) for k in known
        )

    record = None
    for candidate in reversed(pending):  # list is DESC by date -> oldest first
        if is_known(candidate.host):
            db.set_discovery_status(candidate.id, "connected")
            print(f"{candidate.host} : déjà couvert par le catalogue — découverte close")
            continue
        record = candidate
        break
    if record is None:
        print("aucun candidat à connecter (hôtes déjà couverts par le catalogue)")
        db.close()
        return 0
    db.set_discovery_status(record.id, "connecting")
    db.close()
    print(f"connexion de {record.host} ({record.url})")

    sample = (record.evidence or {}).get("sample_manifest")
    task = (
        f"Connect the discovered historical image provider at {record.url} "
        f"(host {record.host}). It serves IIIF"
        + (f" (sample manifest: {sample})" if sample else "")
        + ". Investigate the host to find its IIIF entry point (a Collection "
        "manifest URL, a single manifest, or a search endpoint) using fetch_url. "
        "Then create config/sources/<slug>.yaml with protocol: iiif, base_url, "
        "auth: none, and `extra: {collection: <url>}` (or `{manifest: <url>}`). "
        "Prefer the GENERIC IIIF connector (src/mnemosyne/sources/iiif.py); do "
        "not write a bespoke connector unless the generic one truly cannot work. "
        "Run lint and tests, commit, push and open a PR."
    )
    vault = Vault(cfg.vault_file) if cfg.vault_file.exists() else None
    try:
        result = asyncio.run(
            run_agency(
                cfg,
                task,
                start="coder",
                journal=Journal(cfg.journal_path),
                vault_get=vault.get if vault else None,
            )
        )
    except Exception as exc:  # noqa: BLE001 - dirty tree, missing token, etc.
        db = Database(cfg.db_file())
        db.set_discovery_status(record.id, "new")
        db.close()
        print(f"échec pour {record.host}: {exc}")
        return 1

    from mnemosyne.agents.supervisor import _branch_has_commits

    branch = next((t.get("branch") for t in result.turns if t.get("branch")), None)
    status = "connected" if branch and _branch_has_commits(cfg, branch) else "failed"
    db = Database(cfg.db_file())
    db.set_discovery_status(record.id, status)
    db.close()
    print(
        f"{record.host}: {status} | stop={result.stop_reason} "
        f"| branch={branch or '(aucune)'}"
    )
    return 0 if status == "connected" else 1


def _cmd_prune(args: argparse.Namespace) -> int:
    """Delete old browser session recordings (the harness never does)."""
    cfg = get_config()
    from mnemosyne.browser.recordings import prune_recordings, recordings_root

    root = recordings_root(args.root) if args.root else recordings_root()
    if not root.is_dir():
        print(f"aucun enregistrement sous {root}")
        return 0
    before = sum(1 for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    result = prune_recordings(
        root=root,
        keep=args.keep if args.keep is not None else cfg.agents.recordings_keep,
        grace_s=0 if args.force else 3600,
        dry_run=args.dry_run,
    )
    verb = "à supprimer" if args.dry_run else "supprimés"
    print(f"enregistrements : {before} -> conservés {result.kept}, {verb} {len(result.removed)}")
    print(f"espace libéré   : {result.freed_bytes / 1e6:.0f} Mo")
    if result.skipped_active:
        print(f"actifs (intacts): {', '.join(result.skipped_active)}")
    for name in result.removed:
        print(f"  - {name}")
    return 0


def _cmd_history(args: argparse.Namespace) -> int:
    cfg = get_config()
    from mnemosyne.browser.history import read_history

    path = cfg.data_path / "chrome-profile" / "Default" / "History"
    report = read_history(path, top=args.top)
    if not report.get("exists"):
        print(f"pas d'historique Chrome à {report['path']}")
        return 1
    print(f"URLs distinctes : {report['urls']}")
    print(f"visites         : {report['visits']}")
    print(f"domaines        : {report['domains_count']}")
    if report.get("first_seen"):
        print(f"période         : {report['first_seen']} -> {report['last_seen']}")
    print("\ntop domaines :")
    for domain, n in report["top_domains"]:
        print(f"  {n:5}  {domain}")
    print("\ncibles warmup :")
    for probe, n in report["probes"].items():
        if n:
            print(f"  {n:5}  {probe}")
    return 0


def _cmd_warmup(args: argparse.Namespace) -> int:
    """Post a warmup mission to the browser agent right now."""
    cfg = get_config()
    from mnemosyne.agents.warmup_schedule import pick_goal
    from mnemosyne.db import Database

    goal = pick_goal()
    minutes = args.minutes or 5.0
    mission = (
        f"MISSION WARMUP (~{minutes:.0f} min, lecture seule) — objectif « {goal['name']} ».\n"
        f"Sites : {', '.join(goal.get('sites') or cfg.agents.warmup_sites)}\n"
        f"{goal.get('instruction', 'Parcourt ces sites comme un curieux.')}\n"
        "\nRègles : navigation lente et humaine (attentes de 5 à 20 s, défilement par\n"
        "petites pages, une recherche ou deux, suivi d'un lien ou deux). AUCUNE action\n"
        "sortante : pas de compte, pas de formulaire, pas d'e-mail. Ne crée aucun\n"
        "helper, n'écris à personne. Termine par finish avec un bilan factuel."
    )
    db = Database(cfg.db_file())
    if db.has_open_task(kind="warmup"):
        db.close()
        print("une mission warmup est déjà en attente — rien à poster")
        return 0
    today = datetime.now().date().isoformat()
    db.enqueue_task(
        "browser", mission, turn_cap=cfg.agents.warmup_max_turns, payload={"kind": "warmup"}
    )
    db.incr_counter(f"warmup:{today}")
    db.close()
    print(f"mission warmup « {goal['name']} » (~{minutes:.0f} min) mise en file")
    return 0


def _cmd_telegram_test(args: argparse.Namespace) -> int:
    cfg = get_config()
    notifier = Notifier(cfg.notify.telegram)

    async def run() -> int:
        me = await notifier.get_me()
        print(f"bot: @{(me or {}).get('username', '?')}  enabled={notifier.enabled}")
        ok = await notifier.send("test de connexion — si tu vois ce message, tout marche ✅")
        print("send:", "ok" if ok else "échec")
        if not ok:
            print("→ ouvre la conversation du bot dans Telegram et envoie /start,")
            print("  puis vérifie MNEMOSYNE_TELEGRAM_CHAT_ID (mnemosyne telegram updates).")
        return 0 if ok else 1

    return asyncio.run(run())


def _cmd_telegram_updates(args: argparse.Namespace) -> int:
    cfg = get_config()
    notifier = Notifier(cfg.notify.telegram)

    async def run() -> int:
        me = await notifier.get_me()
        print(f"bot: @{(me or {}).get('username', '?')}")
        updates = await notifier.get_updates()
        print(f"updates: {len(updates)}  (chat_id configuré: {notifier.chat_id})")
        for update in updates[-10:]:
            msg = update.get("message") or {}
            chat = msg.get("chat") or {}
            print(f"  chat_id={chat.get('id')} text={(msg.get('text') or '')[:60]}")
        if not updates:
            print("→ Envoie /start au bot depuis Telegram, puis relance cette commande.")
        return 0

    return asyncio.run(run())


def _cmd_doctor(args: argparse.Namespace) -> int:
    cfg = get_config()
    print("=== mnemosyne doctor ===")
    print(f"root:        {cfg.root}")
    print(f"data dir:    {cfg.data_path}  (exists={cfg.data_path.exists()})")
    print(f"vault:       {cfg.vault_file}  (exists={cfg.vault_file.exists()})")
    print(f"journal:     {cfg.journal_path}")
    print(f"control:     {cfg.control_path}")

    vault = Vault(cfg.vault_file) if cfg.vault_file.exists() else None
    client = LlmClient(cfg, session="mnemosyne-doctor", vault_get=vault.get if vault else None)
    print(f"llm:         {client.describe()}")

    async def check_cdp() -> None:
        import httpx

        from mnemosyne.browser import cdp_url

        url = cdp_url().rstrip("/") + "/json/version"
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                resp = await c.get(url)
            print(f"chrome cdp:  OK ({resp.json().get('Browser', '?')})")
        except Exception as exc:  # noqa: BLE001
            print(f"chrome cdp:  unreachable at {url} — {exc}")

    notifier = Notifier(cfg.notify.telegram)

    async def check_telegram() -> None:
        me = await notifier.get_me()
        print(
            f"telegram:    enabled={notifier.enabled} chat_id={notifier.chat_id} "
            f"bot=@{((me or {}).get('username') or '?')}"
        )

    async def check_all() -> None:
        await check_cdp()
        await check_telegram()

    asyncio.run(check_all())
    return 0


def _cmd_sources(args: argparse.Namespace) -> int:
    cfg = get_config()
    engine = Engine(cfg)
    engine.catalog.sync()
    rows = engine.catalog.list()
    for d in rows:
        status = "enabled" if d.enabled else "disabled"
        record = engine.db.get_source(d.id) or {}
        state = str(record.get("state") or "?")
        failures = int(record.get("failure_count") or 0)
        suffix = f" failures={failures}" if failures else ""
        print(
            f"{d.id:18} {state:10} {d.protocol.value:7} auth={d.auth.value:8} "
            f"[{status}] {d.name}{suffix}"
        )
    return 0


def _cmd_search(args: argparse.Namespace) -> int:
    cfg = get_config()

    async def run() -> int:
        engine = Engine(cfg)
        try:
            # A descriptor edit must be visible without a full restart.
            engine.catalog.sync()
            assets = await engine.search(args.query, source_ids=args.source, limit=args.limit)
        finally:
            await engine.aclose()
        if not assets:
            print("no results")
            return 1
        for a in assets:
            year = a.year or "----"
            print(f"[{a.source_id}] {year} {a.title[:70]}")
            print(f"    {a.page_url}")
        print(f"\n{len(assets)} results")
        return 0

    return asyncio.run(run())


def _cmd_status(args: argparse.Namespace) -> int:
    cfg = get_config()
    engine = Engine(cfg)

    async def run() -> int:
        try:
            status = engine.status()
        finally:
            await engine.aclose()
        gov = status["governor"]
        print(
            f"governor: age={gov['account_age_days']}d pressure={gov['pressure']} "
            f"searches today={gov['today'].get('search', 0)}"
        )
        for domain, pressure in (gov.get("pressure_by_domain") or {}).items():
            print(f"  slow domain: {domain} ×{pressure}")
        for s in status["sources"]:
            extra = ""
            if s.get("failure_count"):
                extra += f" failures={s['failure_count']}"
            if s.get("last_error"):
                extra += f" last_error={str(s['last_error'])[:100]}"
            print(f"  {s['id']:18} {s['state']}{extra}")
        return 0

    return asyncio.run(run())


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    cfg = get_config()
    host = args.host or cfg.api.host
    port = args.port or cfg.api.port
    uvicorn.run("mnemosyne.api.app:app", host=host, port=port, log_level="info")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    import signal

    from mnemosyne.heartbeat import Heartbeat

    cfg = get_config()
    heartbeat = Heartbeat(cfg)
    set_level(args.log_level or cfg.app.log_level)

    async def run() -> int:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                # compose sends SIGTERM before recreating the container: stop and
                # free our leases so the next generation starts immediately
                loop.add_signal_handler(sig, heartbeat.request_stop)
            except (NotImplementedError, RuntimeError):
                pass
        try:
            await heartbeat.run_forever()
        finally:
            heartbeat.release_own_leases()
            await heartbeat.aclose()
        return 0

    try:
        return asyncio.run(run())
    except KeyboardInterrupt:
        print("\nheartbeat stopped")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mnemosyne", description="Archive image provider aggregator"
    )
    parser.add_argument("--log-level", default=None, help="DEBUG/INFO/WARNING/ERROR")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("vault", help="credential vault")
    vsub = p.add_subparsers(dest="vault_command", required=True)
    vi = vsub.add_parser("init", help="create the encrypted vault + key")
    vi.add_argument("--force", action="store_true", help="overwrite an existing key")
    vi.set_defaults(func=_cmd_vault_init)
    vs = vsub.add_parser("set", help="store a secret (e.g. opencode_api_key)")
    vs.add_argument("key")
    vs.add_argument("value")
    vs.set_defaults(func=_cmd_vault_set)
    vl = vsub.add_parser("list", help="list stored secret keys")
    vl.set_defaults(func=_cmd_vault_list)

    ps = sub.add_parser("sources", help="list configured providers")
    ps.set_defaults(func=_cmd_sources)

    psearch = sub.add_parser("search", help="one-shot live search across providers")
    psearch.add_argument("query")
    psearch.add_argument("--source", action="append", default=None, help="restrict to a source id")
    psearch.add_argument("--limit", type=int, default=20)
    psearch.set_defaults(func=_cmd_search)

    pst = sub.add_parser("status", help="catalog + governor status")
    pst.set_defaults(func=_cmd_status)

    pj = sub.add_parser("journal", help="show the daily journal or a service journal")
    pj.add_argument("--date", default=None, help="YYYY-MM-DD (default: today)")
    pj.add_argument("--service", default=None, help="show the journal of one service")
    pj.add_argument("--services", action="store_true", help="list service journals")
    pj.set_defaults(func=_cmd_journal)

    psay = sub.add_parser("say", help="send a message/instruction to the agent")
    psay.add_argument("message")
    psay.set_defaults(func=_cmd_say)

    pllm = sub.add_parser("llm", help="LLM (OpenCode Go) utilities")
    lsub = pllm.add_subparsers(dest="llm_command", required=True)
    lt = lsub.add_parser("test", help="check auth + one round-trip")
    lt.set_defaults(func=_cmd_llm_test)

    phist = sub.add_parser("history", help="report the agent Chrome history (warmup growth)")
    phist.add_argument("--top", type=int, default=15)
    phist.set_defaults(func=_cmd_history)

    ppr = sub.add_parser("prune", help="delete old browser session recordings (disk hygiene)")
    ppr.add_argument(
        "--keep",
        type=int,
        default=None,
        help="recordings to keep (default: agents.recordings_keep)",
    )
    ppr.add_argument(
        "--root",
        default=None,
        help="recordings directory (default: harness workspace)",
    )
    ppr.add_argument("--dry-run", action="store_true", help="list what would be deleted")
    ppr.add_argument("--force", action="store_true", help="ignore the 1 h grace period")
    ppr.set_defaults(func=_cmd_prune)

    pq = sub.add_parser("queue", help="the task queue (what the agents work on)")
    qsub = pq.add_subparsers(dest="queue_cmd", required=True)
    qa = qsub.add_parser("add", help="enqueue a task: starting agent + objective")
    qa.add_argument("objective", help="the task's objective (first message)")
    qa.add_argument("--agent", choices=["coder", "browser", "resolver"], default=None,
                    help="force the starting agent (default: auto-routing)")
    qa.add_argument("--cap", type=int, default=None, help="max turns for the task")
    qa.set_defaults(func=_cmd_queue_add)
    ql = qsub.add_parser("list", help="list tasks (newest first)")
    ql.add_argument("--status", default=None, help="filter: pending/running/done/failed/review")
    ql.set_defaults(func=_cmd_queue_list)
    qc = qsub.add_parser("cancel", help="cancel a task and close its waiting children")
    qc.add_argument("task_id", type=int)
    qc.set_defaults(func=_cmd_queue_cancel)
    qcw = qsub.add_parser(
        "cancel-wait",
        help="cancel a running task's pending questions/waits without cancelling it",
    )
    qcw.add_argument("task_id", type=int)
    qcw.add_argument("--reason", default="annulé par l'opérateur")
    qcw.set_defaults(func=_cmd_queue_cancel_wait)

    pans = sub.add_parser("answer", help="answer an agent's pending question (CLI fallback)")
    pans.add_argument("task_id", type=int)
    pans.add_argument("text", help="your answer")
    pans.set_defaults(func=_cmd_answer)

    pw = sub.add_parser("warmup", help="post a warmup mission to the browser agent")
    pw.add_argument("--minutes", type=float, default=5.0)
    pw.set_defaults(func=_cmd_warmup)

    pagency = sub.add_parser("agency", help="run the coder/browser supervisor on a task")
    pagency.add_argument("task", help="what the agency must achieve")
    pagency.add_argument("--to", choices=["coder", "browser"], default=None,
                         help="force the starting agent (default: auto-routing)")
    pagency.set_defaults(func=_cmd_agency)

    pmsgs = sub.add_parser("messages", help="show the inter-agent mailbox")
    pmsgs.add_argument("--status", default=None, help="filter: pending/running/handled/failed")
    pmsgs.add_argument("--limit", type=int, default=50)
    pmsgs.set_defaults(func=_cmd_messages)

    pres = sub.add_parser("resolve", help="adversarial sentence-to-image resolver")
    rsub = pres.add_subparsers(dest="resolve_command", required=True)
    rig = rsub.add_parser("import-golden", help="validate and import a golden JSONL/JSON dataset")
    rig.add_argument("path", help="golden file (.jsonl or .json array)")
    rig.add_argument("--dry-run", action="store_true", help="validate only, do not write")
    rig.set_defaults(func=_cmd_resolve_import_golden)
    rst = rsub.add_parser("stats", help="show the imported golden dataset")
    rst.set_defaults(func=_cmd_resolve_stats)
    ring = rsub.add_parser("ingest", help="import a corpus of sentences to resolve")
    ring.add_argument("path", help="JSONL / JSON array / transcript document")
    ring.add_argument("--prefix", default=None, help="prefix for derived transcript ids")
    ring.add_argument("--min-words", type=int, default=4, help="skip shorter fragments")
    ring.add_argument("--dry-run", action="store_true")
    ring.set_defaults(func=_cmd_resolve_ingest)
    ren = rsub.add_parser("enqueue", help="enqueue one resolver task for a sentence")
    ren.add_argument("segment_id", help="corpus or golden segment id")
    ren.set_defaults(func=_cmd_resolve_enqueue)
    rctx = rsub.add_parser(
        "context", help="generate the global video context (summary + outline)"
    )
    rctx.add_argument("--video", default=None, help="one video id (default: all)")
    rctx.add_argument("--force", action="store_true", help="regenerate an existing context")
    rctx.add_argument("--dry-run", action="store_true")
    rctx.set_defaults(func=_cmd_resolve_context)
    rcancel = rsub.add_parser(
        "cancel-request",
        help="cancel an open/pr_open source request (proof and actor recorded)",
    )
    rcancel.add_argument("request_id", type=int, help="resolver_requests.id")
    rcancel.add_argument("--reason", required=True, help="operator cancellation reason")
    rcancel.set_defaults(func=_cmd_resolve_cancel_request)

    pdis = sub.add_parser("discover", help="P3: find new providers and store candidates")
    pdis.add_argument("--limit", type=int, default=100)
    pdis.add_argument("--top", type=int, default=20)
    pdis.set_defaults(func=_cmd_discover)

    pobs = sub.add_parser(
        "obs-backfill", help="observatory: import existing tasks/jobs into sessions"
    )
    pobs.add_argument("--days", type=int, default=14)
    pobs.set_defaults(func=_cmd_obs_backfill)

    pdisc = sub.add_parser("discoveries", help="list discovered candidate providers")
    pdisc.add_argument("--status", default=None, help="filter: new/connecting/connected/failed")
    pdisc.set_defaults(func=_cmd_discoveries)

    pcn = sub.add_parser("connect-next", help="connect the next discovery (via the agent loop)")
    pcn.set_defaults(func=_cmd_connect_next)

    ptg = sub.add_parser("telegram", help="Telegram bot utilities")
    tg = ptg.add_subparsers(dest="telegram_command", required=True)
    tt = tg.add_parser("test", help="send a test message to the operator")
    tt.set_defaults(func=_cmd_telegram_test)
    tu = tg.add_parser("updates", help="show received messages and chat ids")
    tu.set_defaults(func=_cmd_telegram_updates)

    pd = sub.add_parser("doctor", help="diagnose config, vault, LLM auth and Chrome")
    pd.set_defaults(func=_cmd_doctor)

    pserve = sub.add_parser("serve", help="run the aggregation API")
    pserve.add_argument("--host", default=None)
    pserve.add_argument("--port", type=int, default=None)
    pserve.set_defaults(func=_cmd_serve)

    prun = sub.add_parser("run", help="run the perpetual heartbeat")
    prun.set_defaults(func=_cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.log_level:
        set_level(args.log_level)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
