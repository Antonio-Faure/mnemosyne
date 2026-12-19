import { lazy, memo, Suspense, useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  RefreshCw,
  SearchX,
  Timer,
  Waypoints,
  X,
} from "lucide-react";

import { BoardCard } from "./BoardCard";
import { ObservatoryNav } from "./ObservatoryNav";
const SessionDrawer = lazy(() =>
  import("./SessionDrawer").then((module) => ({ default: module.SessionDrawer })),
);
import {
  COLUMN_HINTS,
  fetchBoard,
  outcomeClass,
  waitingClass,
  type BoardCard as BoardCardModel,
  type BoardColumn,
  type BoardId,
  type BoardTemporaryFlag,
  type ColumnId,
} from "../lib/board";

const COLUMN_ACCENT: Record<ColumnId, string> = {
  queued: "border-t-slate-500/60",
  running: "border-t-sky-500/60",
  waiting: "border-t-amber-500/60",
  done: "border-t-emerald-500/60",
  failed: "border-t-rose-500/60",
};

function storedBoard(): BoardId {
  const fromUrl = new URLSearchParams(window.location.search).get("board");
  if (fromUrl === "atelier" || fromUrl === "resolver") return fromUrl;
  const value = localStorage.getItem("obs.board");
  return value === "atelier" ? "atelier" : "resolver";
}

function filterKey(kind: "outcome" | "waiting", key: string): string {
  return `${kind}:${key}`;
}

function matchesFilter(card: BoardCardModel, filter: string | null): boolean {
  if (!filter) return true;
  const [kind, key] = filter.split(":", 2);
  if (kind === "outcome") return card.outcome === key;
  if (kind === "waiting") return card.waiting.some((item) => item.type === key);
  return true;
}

function summaryTone(column: ColumnId, key: string): string {
  if (column === "waiting") return waitingClass(key as never);
  return outcomeClass(key);
}

function flagDate(iso: string | null): string | null {
  if (!iso) return null;
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
}

function flagLabel(flags: BoardTemporaryFlag[]): string {
  const who =
    flags.length === 1
      ? (flags[0].name ?? flags[0].source_id)
      : `${flags.length} sources`;
  const dates = new Set(
    flags
      .map((flag) => flag.until)
      .filter((value): value is string => Boolean(value)),
  );
  const until = dates.size === 1 ? flagDate([...dates][0]) : null;
  return until ? `${who} · jusqu’au ${until}` : who;
}

function flagTitle(flags: BoardTemporaryFlag[]): string {
  return flags
    .map((flag) => {
      const name = flag.name ?? flag.source_id;
      const until = flagDate(flag.until);
      return `${name} — ${flag.reason}${
        until ? ` (jusqu’au ${until})` : " (sans échéance)"
      }`;
    })
    .join("\n");
}

const Column = memo(function Column({
  column,
  board,
  activeFilter,
  onFilter,
  onOpen,
  delay = 0,
}: {
  column: BoardColumn;
  board: BoardId;
  activeFilter: string | null;
  onFilter: (filter: string | null) => void;
  onOpen: (card: BoardCardModel) => void;
  delay?: number;
}) {
  const cards = column.cards.filter((card) => matchesFilter(card, activeFilter));
  const hint = COLUMN_HINTS[board][column.id];

  return (
    <section
      className={`obs-enter flex min-h-0 w-[86vw] max-w-[320px] shrink-0 snap-start flex-col rounded-xl border border-t-2 border-ink-700/80 bg-ink-900/70 md:w-auto md:max-w-none md:min-w-[245px] md:flex-1 ${COLUMN_ACCENT[column.id]}`}
      style={delay ? { animationDelay: `${delay}ms` } : undefined}
    >
      <header className="shrink-0 border-b border-ink-700/70 px-3 pb-2.5 pt-3">
        <div className="flex items-baseline justify-between gap-2">
          <h2 className="text-[11.5px] font-semibold uppercase tracking-[0.16em] text-slate-300">
            {column.label}
          </h2>
          <span className="rounded-full bg-ink-800 px-2 py-0.5 text-[11.5px] font-medium text-slate-300">
            {activeFilter ? `${cards.length}/${column.count}` : column.count}
          </span>
        </div>
        <p className="mt-0.5 text-[11.5px] text-slate-400">{hint}</p>
        {column.summary.length > 0 ? (
          <div className="mt-2 flex flex-wrap gap-1">
            {column.summary.map((item) => {
              const key = filterKey(
                column.id === "waiting" ? "waiting" : "outcome",
                item.key,
              );
              const active = activeFilter === key;
              return (
                <button
                  key={item.key}
                  onClick={() => onFilter(active ? null : key)}
                  className={`obs-press inline-flex min-h-6 items-center rounded-full border px-2 py-0.5 text-[11.5px] font-medium transition ${summaryTone(
                    column.id,
                    item.key,
                  )} ${
                    active
                      ? "!border-sky-500/40 !bg-sky-500/15 !text-sky-200 ring-1 ring-inset ring-sky-500/30"
                      : "hover:bg-ink-800/60"
                  }`}
                  aria-pressed={active}
                  title={`Filtrer : ${item.label}`}
                >
                  {item.label} {item.count}
                </button>
              );
            })}
          </div>
        ) : null}
      </header>

      <div className="min-h-0 flex-1 space-y-2 overflow-y-auto p-2">
        {cards.length > 0 ? (
          cards.map((card) => (
            <BoardCard
              key={card.id}
              card={card}
              showAgent={board === "atelier"}
              onOpen={onOpen}
            />
          ))
        ) : (
          <p className="px-2 py-6 text-center text-[11px] text-slate-400">
            {activeFilter
              ? "Aucune carte pour ce filtre."
              : "Rien ici pour l’instant."}
          </p>
        )}
      </div>
    </section>
  );
});

export function BoardView({ onShowResults }: { onShowResults: () => void }) {
  const [board, setBoard] = useState<BoardId>(storedBoard);
  const [activeFilter, setActiveFilter] = useState<string | null>(null);
  const [openCard, setOpenCard] = useState<BoardCardModel | null>(null);

  useEffect(() => {
    localStorage.setItem("obs.board", board);
    const url = new URL(window.location.href);
    url.searchParams.set("board", board);
    window.history.replaceState(null, "", url);
    setActiveFilter(null);
  }, [board]);

  const query = useQuery({
    queryKey: ["board", board],
    queryFn: () => fetchBoard(board),
    // Fast while something runs, calm when the board is idle: the endpoint
    // rebuilds the whole board (~135 KB) on every call.
    refetchInterval: (query) => {
      const data = query.state.data as
        | { columns?: { id: string; count: number }[] }
        | undefined;
      const running = data?.columns?.some(
        (column) => column.id === "running" && column.count > 0,
      );
      return running ? 4000 : 12000;
    },
    staleTime: 3000,
  });

  const columns = query.data?.columns ?? [];
  const temporaryFlags = query.data?.temporary_flags ?? [];
  const openedCard = useMemo(() => {
    if (!openCard) return null;
    for (const column of columns) {
      const found = column.cards.find((card) => card.id === openCard.id);
      if (found) return found;
    }
    return openCard;
  }, [columns, openCard]);
  const total = useMemo(
    () => columns.reduce((sum, column) => sum + column.count, 0),
    [columns],
  );
  const filterLabel = useMemo(() => {
    if (!activeFilter) return null;
    const [kind, key] = activeFilter.split(":", 2);
    for (const column of columns) {
      const found = column.summary.find((item) => item.key === key);
      if (found && (kind === "waiting" || column.id !== "waiting")) return found.label;
    }
    return key;
  }, [activeFilter, columns]);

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
          active={board}
          onSelectBoard={setBoard}
          onShowResults={onShowResults}
        />

        {temporaryFlags.length > 0 ? (
          <span
            className="hidden max-w-full items-center gap-1 rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-[11px] font-medium text-amber-300 sm:inline-flex"
            title={flagTitle(temporaryFlags)}
          >
            <Timer size={11} className="shrink-0" />
            <span className="truncate">
              Pause temporaire · {flagLabel(temporaryFlags)}
            </span>
          </span>
        ) : null}

        <div className="ml-auto flex items-center gap-2 text-[11.5px] text-slate-400">
          {activeFilter ? (
            <button
              onClick={() => setActiveFilter(null)}
              className="obs-press inline-flex items-center gap-1 rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-300 hover:bg-sky-500/15"
              title="Retirer le filtre"
            >
              <SearchX size={11} />
              {filterLabel}
              <X size={10} />
            </button>
          ) : null}
          <span className="whitespace-nowrap">
            {total} carte{total === 1 ? "" : "s"}
          </span>
          <span className="h-4 w-px bg-ink-700" />
          <span className="inline-flex items-center gap-1.5">
            <span
              className={`obs-live-dot h-1.5 w-1.5 rounded-full ${
                query.isError
                  ? "bg-rose-400 text-rose-400"
                  : "bg-emerald-400 text-emerald-400"
              }`}
            />
            {query.isFetching ? "mise à jour…" : "direct"}
          </span>
          <button
            onClick={() => query.refetch()}
            className="obs-press group grid h-7 w-7 place-items-center rounded-md border border-ink-700 text-slate-400 transition hover:border-sky-500/40 hover:bg-ink-800/60 hover:text-sky-200 hover:shadow-sm"
            title="Rafraîchir"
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

      <main className="min-h-0 flex-1 snap-x snap-mandatory scroll-px-2 overflow-x-auto p-2.5 sm:p-3">
        {query.isLoading ? (
          <div className="flex h-full gap-2">
            {[0, 1, 2, 3, 4].map((index) => (
              <div
                key={index}
                className="flex min-h-0 w-[86vw] max-w-[320px] shrink-0 flex-col rounded-xl border border-ink-700/60 bg-ink-900/60 md:w-auto md:max-w-none md:min-w-[245px] md:flex-1"
              >
                <div className="border-b border-ink-700/60 p-3">
                  <div className="obs-skeleton h-3 w-24 rounded bg-ink-800" />
                  <div className="obs-skeleton mt-2 h-2.5 w-36 rounded bg-ink-800/70" />
                </div>
                <div className="space-y-2 p-2">
                  {[0, 1, 2].map((row) => (
                    <div
                      key={row}
                      className="obs-skeleton h-28 rounded-lg border border-ink-700/50 bg-ink-850/70"
                    />
                  ))}
                </div>
              </div>
            ))}
          </div>
        ) : query.isError ? (
          <div className="mx-auto mt-10 flex max-w-md items-start gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-[11px] text-rose-200">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <div>
              <p className="font-medium">Le tableau n’a pas pu être chargé.</p>
              <p className="mt-0.5 text-rose-200/70">
                Vérifie que l’API observatoire répond, puis rafraîchis.
              </p>
            </div>
          </div>
        ) : (
          <div className="flex h-full min-w-0 flex-col gap-2 md:min-w-[1265px]">
            {total === 0 ? (
              <div className="flex items-center gap-2 px-1 py-2 text-[11.5px] text-slate-400">
                <SearchX size={13} className="shrink-0" />
                {board === "resolver"
                  ? "Aucune résolution pour l’instant — les nouvelles phrases importées apparaîtront ici."
                  : "Aucune mission de source pour l’instant — les demandes du Résolveur apparaîtront ici."}
              </div>
            ) : null}
            <div className="flex min-h-0 flex-1 gap-2">
              {columns.map((column, index) => (
                <Column
                  key={column.id}
                  column={column}
                  board={board}
                  activeFilter={activeFilter}
                  onFilter={setActiveFilter}
                  onOpen={setOpenCard}
                  delay={index * 35}
                />
              ))}
            </div>
          </div>
        )}
      </main>
      {openedCard ? (
        <Suspense
          fallback={
            <div className="fixed inset-0 z-[60] grid place-items-center bg-ink-950 text-[11px] text-slate-400 backdrop-blur-sm">
              Chargement de la session…
            </div>
          }
        >
          <SessionDrawer card={openedCard} onClose={() => setOpenCard(null)} />
        </Suspense>
      ) : null}
    </div>
  );
}
