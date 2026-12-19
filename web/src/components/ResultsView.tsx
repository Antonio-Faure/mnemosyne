import { memo, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  ExternalLink,
  ImageOff,
  Images,
  MinusCircle,
  RefreshCw,
  Waypoints,
  XCircle,
} from "lucide-react";

import { fetchResults } from "../lib/api";
import type { BoardId } from "../lib/board";
import type { ResolverResult } from "../lib/types";
import { ObservatoryNav } from "./ObservatoryNav";

type ResultFilter = "all" | "image" | "none";

function statusTone(status: string): string {
  switch (status) {
    case "match":
      return "border-emerald-500/30 bg-emerald-500/10 text-emerald-300";
    case "partial":
      return "border-teal-500/30 bg-teal-500/10 text-teal-300";
    case "ambiguous":
      return "border-amber-500/30 bg-amber-500/10 text-amber-300";
    default:
      return "border-slate-600 bg-slate-600/10 text-slate-400";
  }
}

function statusRail(status: string): string {
  switch (status) {
    case "match":
      return "border-l-emerald-500/60";
    case "partial":
      return "border-l-teal-500/60";
    case "ambiguous":
      return "border-l-amber-500/60";
    default:
      return "border-l-slate-500/35";
  }
}

function statusWash(status: string): string {
  switch (status) {
    case "match":
      return "from-emerald-500/[0.055]";
    case "partial":
      return "from-teal-500/[0.055]";
    case "ambiguous":
      return "from-amber-500/[0.055]";
    default:
      return "from-slate-500/[0.03]";
  }
}

function reviewTone(decision: string): string {
  if (decision === "valide") return "text-emerald-300";
  if (decision === "refuse") return "text-rose-300";
  return "text-amber-300";
}

function reviewLabel(decision: string): string {
  if (decision === "valide") return "Validé opérateur";
  if (decision === "refuse") return "Refusé opérateur";
  return "À revoir";
}

function reviewInfo(result: ResolverResult) {
  if (result.review) {
    const decision = result.review.decision;
    return {
      label: reviewLabel(decision),
      tone: reviewTone(decision),
      Icon: decision === "valide" ? CheckCircle2 : decision === "refuse" ? XCircle : AlertTriangle,
      title: result.review.notes || undefined,
    };
  }
  if (result.status === "match" || result.status === "partial") {
    return {
      label: "Validation en attente",
      tone: "text-amber-300",
      Icon: Clock,
      title: "Une image de match/partiel doit être validée par l’opérateur.",
    };
  }
  return {
    label: "Validation non requise",
    tone: "text-slate-400",
    Icon: MinusCircle,
    title: "Aucun match : pas de validation d’image nécessaire.",
  };
}

function formatBytes(value: number | null): string | null {
  if (!value) return null;
  if (value < 1024) return `${value} o`;
  if (value < 1024 * 1024) return `${Math.round(value / 1024)} Ko`;
  return `${(value / (1024 * 1024)).toFixed(1)} Mo`;
}

function ContextBlock({ label, text }: { label: string; text: string }) {
  const [expanded, setExpanded] = useState(false);
  if (!text.trim()) return null;
  const long = text.length > 260;
  return (
    <div className="mt-3 border-l-2 border-sky-500/25 pl-2.5">
      <div className="text-[10px] font-medium uppercase tracking-[0.1em] text-slate-400">
        {label}
      </div>
      <p
        className={`mt-0.5 whitespace-pre-wrap text-[12.5px] leading-relaxed text-slate-300 ${
          long && !expanded ? "line-clamp-4" : ""
        }`}
      >
        {text}
      </p>
      {long ? (
        <button
          onClick={() => setExpanded((value) => !value)}
          className="obs-press mt-1.5 inline-flex items-center gap-1 rounded-md border border-sky-500/25 bg-sky-500/[0.06] px-2 py-0.5 text-[11px] font-medium text-sky-300 transition hover:border-sky-500/45 hover:bg-sky-500/10 hover:text-sky-200"
          aria-expanded={expanded}
        >
          {expanded ? <ChevronUp size={10} /> : <ChevronDown size={10} />}
          {expanded ? "Réduire" : "Lire tout"}
        </button>
      ) : null}
    </div>
  );
}

function ResultImage({ result }: { result: ResolverResult }) {
  const [failed, setFailed] = useState(false);
  const [shown, setShown] = useState(false);
  if (!result.image_url || failed) {
    return (
      <div className="flex min-h-14 flex-wrap items-center justify-center gap-x-2 gap-y-1 rounded-lg border border-dashed border-ink-700 bg-ink-800/30 px-3 py-2 text-center">
        <ImageOff size={14} className="text-slate-400" />
        <p className="text-[11.5px] text-slate-400">
          {failed
            ? "Image bloquée par l’institution — ouvrez l’URL d’origine."
            : "Aucune image retenue"}
        </p>
        {failed && result.image_url ? (
          <a
            href={result.image_url}
            target="_blank"
            rel="noreferrer"
            className="obs-link text-[11px] text-sky-300"
          >
            Ouvrir l’URL d’origine
          </a>
        ) : null}
      </div>
    );
  }
  if (!shown) {
    return (
      <div className="flex min-h-24 flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-ink-700 bg-ink-800/30 px-3 py-4 text-center">
        <Images size={16} className="text-slate-400" />
        <p className="text-[11.5px] text-slate-400">
          Image non chargée — aucune requête envoyée à l’institution.
        </p>
        <div className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1">
          <button
            type="button"
            onClick={() => setShown(true)}
            className="obs-sheen obs-press inline-flex items-center gap-1 rounded-md border border-sky-500/30 bg-sky-500/10 px-2.5 py-1 text-[11.5px] font-medium text-sky-200 transition hover:bg-sky-500/15 hover:shadow-sm"
          >
            <Images size={11} />
            Afficher l’image
          </button>
          <a
            href={result.image_url}
            target="_blank"
            rel="noreferrer"
            className="obs-link text-[11px] text-sky-300"
          >
            Ouvrir l’URL d’origine
          </a>
        </div>
      </div>
    );
  }
  return (
    <a
      href={result.image_url}
      target="_blank"
      rel="noreferrer"
      className="obs-image-zoom block overflow-hidden rounded-lg border border-ink-700 bg-ink-800/30"
      title="Ouvrir l’image d’origine"
    >
      <img
        src={result.image_url}
        alt={result.image_context || result.sentence}
        loading="eager"
        decoding="async"
        referrerPolicy="no-referrer"
        className="h-auto w-full"
        onError={() => setFailed(true)}
      />
    </a>
  );
}

const ResultCard = memo(function ResultCard({
  result,
}: {
  result: ResolverResult;
}) {
  const dimensions =
    result.width && result.height ? `${result.width} × ${result.height}` : null;
  const size = formatBytes(result.image_bytes);
  return (
    <article
      className={`obs-cv-result obs-lift relative mb-4 flex min-w-0 break-inside-avoid flex-col rounded-xl border border-l-2 border-ink-700/80 bg-ink-850/95 bg-gradient-to-br ${statusWash(
        result.status,
      )} via-transparent to-transparent p-3 shadow-sm ${
        statusRail(result.status)
      }`}
    >
      <div className="flex flex-wrap items-start gap-2">
        <p className="min-w-0 flex-1 text-[15px] font-medium leading-snug text-slate-100">
          « {result.sentence || "Phrase indisponible"} »
        </p>
        <span
          className={`shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-medium ${statusTone(
            result.status,
          )}`}
        >
          {result.status_label}
        </span>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10.5px] text-slate-400">
        {(() => {
          const review = reviewInfo(result);
          return (
            <span
              className={`inline-flex items-center gap-1 rounded-full border border-ink-700/60 bg-ink-900/30 px-1.5 py-0.5 font-medium ${review.tone}`}
              title={review.title}
            >
              <review.Icon size={10} />
              {review.label}
            </span>
          );
        })()}
        {result.source_name ? (
          <span
            className="inline-flex max-w-[60%] items-center gap-1 rounded-full border border-ink-700/60 bg-ink-900/30 px-1.5 py-0.5"
            title={result.source_name}
          >
            <Waypoints size={9} className="shrink-0 text-sky-300/70" />
            <span className="truncate">{result.source_name}</span>
          </span>
        ) : null}
        <span className="rounded-full border border-ink-700/60 bg-ink-900/30 px-1.5 py-0.5 font-mono">
          résolution #{result.task_id}
        </span>
      </div>

      <div className="mt-3">
        <ResultImage result={result} />
      </div>

      {dimensions || size || result.segment_id ? (
        <div className="mt-2 flex flex-wrap items-center gap-1.5 font-mono text-[10px] text-slate-400">
          {dimensions ? (
            <span className="rounded-full border border-ink-700/60 bg-ink-900/30 px-1.5 py-0.5">
              {dimensions}
            </span>
          ) : null}
          {size ? (
            <span className="rounded-full border border-ink-700/60 bg-ink-900/30 px-1.5 py-0.5">
              {size}
            </span>
          ) : null}
          {result.segment_id ? (
            <span
              className="max-w-[55%] truncate rounded-full border border-ink-700/60 bg-ink-900/30 px-1.5 py-0.5"
              title={result.segment_id}
            >
              {result.segment_id}
            </span>
          ) : null}
        </div>
      ) : null}

      {result.context ? (
        <ContextBlock label="Contexte de la phrase" text={result.context} />
      ) : null}
      {result.image_context ? (
        <ContextBlock label="Ce que montre l’image" text={result.image_context} />
      ) : null}
      {!result.context && !result.image_context && result.evidence ? (
        <ContextBlock label="Contexte / preuve" text={result.evidence} />
      ) : null}

      {result.evidence || result.illustration_evidence ? (
        <details className="mt-2.5 rounded-md border border-ink-700/50 bg-ink-850/40 px-2.5 py-1.5 text-[11.5px] text-slate-400 transition-colors hover:border-ink-600/70">
          <summary className="cursor-pointer font-medium marker:text-sky-400/70">
            Preuves et droits
          </summary>
          <div className="mt-2 space-y-2 whitespace-pre-wrap leading-relaxed">
            {result.evidence ? <p>{result.evidence}</p> : null}
            {result.illustration_evidence &&
            result.illustration_evidence !== result.evidence ? (
              <p>{result.illustration_evidence}</p>
            ) : null}
          </div>
        </details>
      ) : null}

      <div className="mt-auto flex flex-wrap gap-2 border-t border-ink-700/60 pt-2.5 text-[11px]">
        {result.page_url ? (
          <a
            href={result.page_url}
            target="_blank"
            rel="noreferrer"
            className="obs-press inline-flex items-center gap-1 rounded-md border border-ink-700/70 bg-ink-900/30 px-2 py-1 font-medium text-sky-300 transition hover:border-sky-500/40 hover:bg-sky-500/[0.06] hover:text-sky-200"
          >
            <ExternalLink size={11} />
            Voir la notice
          </a>
        ) : null}
        {result.image_url ? (
          <a
            href={result.image_url}
            target="_blank"
            rel="noreferrer"
            className="obs-press inline-flex items-center gap-1 rounded-md border border-ink-700/70 bg-ink-900/30 px-2 py-1 font-medium text-sky-300 transition hover:border-sky-500/40 hover:bg-sky-500/[0.06] hover:text-sky-200"
          >
            <Images size={11} />
            Ouvrir l’image
          </a>
        ) : null}
      </div>
    </article>
  );
});

export function ResultsView({ onShowBoard }: { onShowBoard: (board: BoardId) => void }) {
  const [filter, setFilter] = useState<ResultFilter>("all");
  const query = useQuery({
    queryKey: ["resolver-results"],
    queryFn: fetchResults,
    refetchInterval: 20000,
    staleTime: 10000,
  });
  const results = query.data?.results ?? [];
  const imageCount = useMemo(
    () => results.filter((result) => result.has_image).length,
    [results],
  );
  const filtered = useMemo(
    () =>
      results.filter((result) =>
        filter === "all"
          ? true
          : filter === "image"
            ? result.has_image
            : !result.has_image,
      ),
    [results, filter],
  );
  const options: { id: ResultFilter; label: string; count: number }[] = [
    { id: "all", label: "Tous", count: results.length },
    { id: "image", label: "Avec image", count: imageCount },
    { id: "none", label: "Sans image", count: results.length - imageCount },
  ];

  return (
    <div className="flex h-full min-h-0 flex-col bg-ink-950 text-slate-200">
      <header className="obs-glass flex shrink-0 flex-wrap items-center gap-2 border-b border-ink-700/80 px-3 py-2 sm:gap-3 sm:px-4">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-sky-500/10 text-sky-400 ring-1 ring-inset ring-sky-500/20 transition-transform duration-300 hover:rotate-6">
          <Waypoints size={16} strokeWidth={1.8} />
        </span>
        <div className="hidden leading-tight sm:block">
          <div className="text-[13px] font-semibold tracking-tight text-slate-100">
            Mnemosyne
          </div>
          <div className="text-[11px] uppercase tracking-[0.18em] text-slate-400">
            Observatoire
          </div>
        </div>

        <span className="hidden h-6 w-px bg-ink-700/80 sm:block" />

        <ObservatoryNav
          active="results"
          onSelectBoard={onShowBoard}
          onShowResults={() => {}}
        />

        <div className="ml-auto flex shrink-0 items-center gap-2 text-[11px] text-slate-400">
          <span className="whitespace-nowrap sm:hidden">
            {results.length} · {imageCount} img.
          </span>
          <span className="hidden whitespace-nowrap sm:inline">
            {results.length} résultat{results.length === 1 ? "" : "s"} ·{" "}
            {imageCount} image{imageCount === 1 ? "" : "s"}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span
              className={`obs-live-dot h-1.5 w-1.5 rounded-full ${
                query.isError
                  ? "bg-rose-400 text-rose-400"
                  : "bg-emerald-400 text-emerald-400"
              }`}
            />
            <span className="hidden sm:inline">
              {query.isFetching ? "mise à jour…" : "direct"}
            </span>
          </span>
          <button
            onClick={() => void query.refetch()}
            className="obs-press group grid h-7 w-7 place-items-center rounded-md border border-ink-700 text-slate-400 transition hover:border-sky-500/40 hover:bg-ink-800/60 hover:text-sky-200 hover:shadow-sm"
            title="Rafraîchir les résultats"
          >
            <RefreshCw
              size={12}
              className={
                query.isFetching
                  ? "animate-spin"
                  : "transition-transform duration-200 group-hover:rotate-45"
              }
            />
          </button>
        </div>
      </header>

      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-ink-700/60 bg-ink-850/60 px-3 py-1.5 sm:px-4">
        <span className="text-[11px] font-medium text-slate-400">Filtre</span>
        <div className="flex flex-wrap gap-1">
          {options.map((option) => {
            const active = filter === option.id;
            return (
              <button
                key={option.id}
                onClick={() => setFilter(option.id)}
                className={`obs-press inline-flex min-h-6 items-center rounded-full border px-2 py-0.5 text-[11.5px] font-medium transition ${
                  active
                    ? "border-sky-500/40 bg-sky-500/15 text-sky-200"
                    : "border-ink-600 text-slate-400 hover:border-ink-500 hover:text-slate-200"
                }`}
                aria-pressed={active}
              >
                {option.label}{" "}
                <span className="ml-1 tabular-nums text-slate-400">
                  {option.count}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      <main className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-3 sm:p-4">
        {query.isLoading ? (
          <div className="mx-auto max-w-[1400px] columns-1 gap-4 lg:columns-2">
            {[0, 1, 2, 3].map((index) => (
              <div
                key={index}
                className="obs-skeleton mb-4 h-[28rem] break-inside-avoid rounded-xl border border-ink-700/60 bg-ink-850/60"
              />
            ))}
          </div>
        ) : query.isError ? (
          <div className="mx-auto mt-10 flex max-w-md items-start gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-[11.5px] text-rose-200">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <div>
              <p className="font-medium">Les résultats n’ont pas pu être chargés.</p>
              <p className="mt-0.5 text-rose-200/70">
                Vérifie que l’API observatoire répond, puis rafraîchis.
              </p>
            </div>
          </div>
        ) : filtered.length ? (
          <div className="mx-auto max-w-[1400px] columns-1 gap-4 lg:columns-2">
            {filtered.map((result) => (
              <ResultCard key={result.task_id} result={result} />
            ))}
          </div>
        ) : (
          <div className="mx-auto flex max-w-md flex-col items-center px-4 py-20 text-center">
            <span className="obs-float grid h-10 w-10 place-items-center rounded-xl border border-ink-700 text-slate-400">
              <Images size={18} />
            </span>
            <p className="mt-3 text-[13px] font-medium text-slate-300">
              Aucun résultat pour ce filtre.
            </p>
            <p className="mt-1 text-[11.5px] leading-relaxed text-slate-400">
              Les résolutions terminées apparaîtront ici avec leur image et leur
              contexte.
            </p>
          </div>
        )}
      </main>
    </div>
  );
}
