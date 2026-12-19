import { useEffect, useRef } from "react";
import { createPortal } from "react-dom";
import { Boxes, ScanSearch, X } from "lucide-react";

import { Conversation } from "./Conversation";
import { useSessionTimeline } from "../hooks/useSessionTimeline";
import {
  agentLabel,
  outcomeClass,
  waitingClass,
  type BoardCard as BoardCardModel,
} from "../lib/board";
import { durationLabel } from "../lib/format";
import type { Session } from "../lib/types";

function fallbackSession(card: BoardCardModel): Session {
  const terminal = ["done", "failed", "cancelled"].includes(card.status);
  return {
    id: card.links.session,
    family: "task",
    type: card.agent ?? "resolver",
    title: card.title,
    agent: card.current_agent,
    status: card.status,
    notable: true,
    started_at: card.created_at,
    ended_at: terminal ? card.updated_at : null,
    updated_at: card.updated_at,
    meta: null,
    event_count: 0,
  };
}

function CardBadges({ card }: { card: BoardCardModel }) {
  return (
    <div className="flex flex-wrap items-center gap-1">
      {card.waiting.map((item) => (
        <span
          key={item.type}
          className={`inline-flex min-h-6 items-center whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-medium ${waitingClass(item.type)}`}
          title={item.detail || undefined}
        >
          {item.label}
        </span>
      ))}
      {card.outcome_label ? (
        <span
          className={`inline-flex min-h-6 items-center whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-medium ${outcomeClass(card.outcome)}`}
        >
          {card.outcome_label}
        </span>
      ) : null}
      {card.kind === "resolution" && (card.source_count ?? 0) > 0 ? (
        <span className="inline-flex min-h-6 items-center whitespace-nowrap rounded-full border border-ink-600 bg-ink-800 px-2 py-0.5 text-[11px] font-medium text-slate-300">
          {card.source_count} source{(card.source_count ?? 0) > 1 ? "s" : ""}
        </span>
      ) : null}
      {card.kind === "mission" && (card.request_count ?? 0) > 0 ? (
        <span className="inline-flex min-h-6 items-center whitespace-nowrap rounded-full border border-ink-600 bg-ink-800 px-2 py-0.5 text-[11px] font-medium text-slate-300">
          {card.request_count} résolution{(card.request_count ?? 0) > 1 ? "s" : ""}
        </span>
      ) : null}
    </div>
  );
}

const NEUTRAL_PALETTE = {
  line: "from-ink-600/70 via-ink-700/25 to-transparent",
  wash: "from-ink-800/50 via-transparent to-transparent",
  icon: "border-ink-700 bg-ink-800 text-slate-400 ring-ink-700",
};

function headerPalette(card: BoardCardModel) {
  if (
    card.status === "failed" ||
    ["technique", "no_access", "failed", "cancelled", "refused"].includes(
      card.outcome ?? "",
    )
  ) {
    return {
      line: "from-rose-500/70 via-rose-500/20 to-transparent",
      wash: "from-rose-500/[0.08] via-transparent to-transparent",
      icon: "border-rose-500/25 bg-rose-500/10 text-rose-300 ring-rose-500/20",
    };
  }
  if (card.waiting.length) {
    const type = card.waiting[0].type;
    if (type === "sources") {
      return {
        line: "from-pink-500/70 via-pink-500/20 to-transparent",
        wash: "from-pink-500/[0.08] via-transparent to-transparent",
        icon: "border-pink-500/25 bg-pink-500/10 text-pink-300 ring-pink-500/20",
      };
    }
    if (type === "email") {
      return {
        line: "from-sky-500/70 via-sky-500/20 to-transparent",
        wash: "from-sky-500/[0.08] via-transparent to-transparent",
        icon: "border-sky-500/25 bg-sky-500/10 text-sky-300 ring-sky-500/20",
      };
    }
    if (type === "operator") {
      return {
        line: "from-amber-500/70 via-amber-500/20 to-transparent",
        wash: "from-amber-500/[0.08] via-transparent to-transparent",
        icon: "border-amber-500/25 bg-amber-500/10 text-amber-300 ring-amber-500/20",
      };
    }
    return {
      line: "from-violet-500/70 via-violet-500/20 to-transparent",
      wash: "from-violet-500/[0.08] via-transparent to-transparent",
      icon: "border-violet-500/25 bg-violet-500/10 text-violet-300 ring-violet-500/20",
    };
  }
  if (["match", "added"].includes(card.outcome ?? "")) {
    return {
      line: "from-emerald-500/70 via-emerald-500/20 to-transparent",
      wash: "from-emerald-500/[0.08] via-transparent to-transparent",
      icon: "border-emerald-500/25 bg-emerald-500/10 text-emerald-300 ring-emerald-500/20",
    };
  }
  if (["partial", "covered"].includes(card.outcome ?? "")) {
    return {
      line: "from-teal-500/70 via-teal-500/20 to-transparent",
      wash: "from-teal-500/[0.08] via-transparent to-transparent",
      icon: "border-teal-500/25 bg-teal-500/10 text-teal-300 ring-teal-500/20",
    };
  }
  if (
    ["ambiguous", "abandoned"].includes(card.outcome ?? "") ||
    card.status === "waiting"
  ) {
    return {
      line: "from-amber-500/70 via-amber-500/20 to-transparent",
      wash: "from-amber-500/[0.08] via-transparent to-transparent",
      icon: "border-amber-500/25 bg-amber-500/10 text-amber-300 ring-amber-500/20",
    };
  }
  if (card.status === "running") {
    return {
      line: "from-sky-500/70 via-sky-500/20 to-transparent",
      wash: "from-sky-500/[0.08] via-transparent to-transparent",
      icon: "border-sky-500/25 bg-sky-500/10 text-sky-300 ring-sky-500/20",
    };
  }
  const agent = card.current_agent ?? card.agent;
  if (agent === "coder") {
    return {
      line: "from-violet-500/60 via-violet-500/20 to-transparent",
      wash: "from-violet-500/[0.06] via-transparent to-transparent",
      icon: "border-violet-500/25 bg-violet-500/10 text-violet-300 ring-violet-500/20",
    };
  }
  if (agent === "browser") {
    return {
      line: "from-sky-500/60 via-sky-500/20 to-transparent",
      wash: "from-sky-500/[0.06] via-transparent to-transparent",
      icon: "border-sky-500/25 bg-sky-500/10 text-sky-300 ring-sky-500/20",
    };
  }
  if (agent === "resolver") {
    return {
      line: "from-pink-500/60 via-pink-500/20 to-transparent",
      wash: "from-pink-500/[0.06] via-transparent to-transparent",
      icon: "border-pink-500/25 bg-pink-500/10 text-pink-300 ring-pink-500/20",
    };
  }
  return NEUTRAL_PALETTE;
}

const FOCUSABLE =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function SessionDrawer({
  card,
  onClose,
}: {
  card: BoardCardModel;
  onClose: () => void;
}) {
  const timeline = useSessionTimeline(card.links.session);
  const session = timeline.session ?? fallbackSession(card);
  const agent = card.current_agent ?? card.agent;
  const palette = headerPalette(card);
  const agents = Array.from(
    new Set(
      (card.agents.length ? card.agents : [agent]).filter(
        (value): value is string => Boolean(value),
      ),
    ),
  );
  const dialogRef = useRef<HTMLDivElement>(null);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const hasBadges =
    card.waiting.length > 0 ||
    Boolean(card.outcome_label) ||
    (card.kind === "resolution" && (card.source_count ?? 0) > 0) ||
    (card.kind === "mission" && (card.request_count ?? 0) > 0);

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const root = document.getElementById("root");
    const previousOverflow = document.body.style.overflow;
    root?.setAttribute("inert", "");
    document.body.style.overflow = "hidden";
    titleRef.current?.focus();

    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab" || !dialogRef.current) return;
      const focusable = Array.from(
        dialogRef.current.querySelectorAll<HTMLElement>(FOCUSABLE),
      ).filter((element) => element.getClientRects().length > 0);
      if (!focusable.length) return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      root?.removeAttribute("inert");
      document.body.style.overflow = previousOverflow;
      previous?.focus?.();
    };
  }, []);

  return createPortal(
    <div
      className="obs-fade fixed inset-0 z-[60] flex bg-stone-950/20 p-2 backdrop-blur-md sm:p-3"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
      role="dialog"
      aria-modal="true"
      aria-labelledby="session-drawer-title"
    >
      <div
        ref={dialogRef}
        className="obs-panel flex min-w-0 flex-1 flex-col overflow-hidden rounded-xl border border-ink-600/90 bg-ink-900 shadow-2xl"
      >
        <header
          className={`obs-glass relative flex shrink-0 items-start gap-3 border-b border-ink-700/80 bg-gradient-to-r ${palette.wash} px-4 py-3`}
        >
          <span
            className={`pointer-events-none absolute inset-x-0 top-0 h-0.5 bg-gradient-to-r ${palette.line}`}
          />
          <span
            className={`mt-0.5 grid h-8 w-8 shrink-0 place-items-center rounded-lg border ring-1 ring-inset transition-transform duration-300 hover:rotate-6 ${palette.icon}`}
          >
            {card.kind === "resolution" ? (
              <ScanSearch size={15} strokeWidth={1.8} />
            ) : (
              <Boxes size={15} strokeWidth={1.8} />
            )}
          </span>

          <div className="min-w-0 flex-1">
            <h2
              ref={titleRef}
              id="session-drawer-title"
              tabIndex={-1}
              className="line-clamp-2 text-[15.5px] font-semibold leading-snug tracking-tight text-slate-100 outline-none"
              style={{ outline: "none" }}
              title={card.title}
            >
              {card.title}
            </h2>
            <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11.5px] text-slate-400">
              {hasBadges ? (
                <>
                  <CardBadges card={card} />
                  <span className="text-slate-700">·</span>
                </>
              ) : null}
              <span>
                {card.kind === "resolution" ? "résolution" : "mission"} #
                {card.task_id}
              </span>
              {agents.length <= 1 ? (
                <>
                  <span className="text-slate-700">·</span>
                  <span>{agentLabel(agent)}</span>
                </>
              ) : null}
              <span className="text-slate-700">·</span>
              <span
                className="tabular-nums"
                title="Durée entre le début et la fin de la session"
              >
                durée {durationLabel(session)}
              </span>
              {timeline.live ? (
                <span className="inline-flex items-center gap-1.5 text-emerald-400">
                  <span className="obs-live-dot h-1.5 w-1.5 animate-pulse rounded-full bg-emerald-400 text-emerald-400" />
                  en cours
                </span>
              ) : null}
            </div>
          </div>

          <button
            onClick={onClose}
            className="obs-press mt-0.5 grid h-11 w-11 shrink-0 place-items-center rounded-md border border-ink-700 text-slate-400 transition hover:-rotate-6 hover:scale-105 hover:border-rose-500/40 hover:bg-rose-500/5 hover:text-rose-300 sm:h-9 sm:w-9"
            title="Fermer la session"
            aria-label="Fermer la session"
          >
            <X size={18} />
          </button>
        </header>

        <Conversation
          key={card.links.session}
          events={timeline.events}
          agents={agents}
          defaultAgent={agent}
          loading={timeline.loading}
          error={timeline.error}
          onRetry={timeline.refetch}
          follow={timeline.live}
          live={timeline.live}
        />
      </div>
    </div>,
    document.body,
  );
}
