import { memo } from "react";
import {
  Boxes,
  GitPullRequest,
  Layers,
  Mail,
  PanelRight,
  RotateCcw,
  ScanSearch,
  UserRound,
} from "lucide-react";

import {
  agentColor,
  agentLabel,
  relativeTime,
  type BoardCard as BoardCardModel,
  type BoardMission,
  type BoardResolution,
  type WaitingType,
} from "../lib/board";

function WaitingIcon({ type }: { type: WaitingType }) {
  if (type === "operator") return <UserRound size={12} />;
  if (type === "sources") return <Layers size={12} />;
  if (type === "email") return <Mail size={12} />;
  return <RotateCcw size={12} />;
}

function outcomeText(outcome: string | null | undefined): string {
  switch (outcome) {
    case "match":
    case "added":
      return "text-emerald-300";
    case "partial":
    case "covered":
      return "text-teal-300";
    case "ambiguous":
    case "abandoned":
      return "text-orange-300";
    case "technique":
    case "no_access":
      return "text-rose-300";
    case "failed":
    case "budget":
      return "text-red-300";
    case "cancelled":
      return "text-slate-300";
    case "no_match":
    case "refused":
      return "text-slate-200";
    default:
      return "text-slate-400";
  }
}

function waitingText(type: WaitingType): string {
  if (type === "operator") return "text-amber-300";
  if (type === "sources") return "text-pink-300";
  if (type === "email") return "text-sky-300";
  return "text-violet-300";
}

function prLabel(state: string | null | undefined): string {
  if (state === "merged") return "PR mergée";
  if (state === "closed") return "PR fermée";
  if (state === "open") return "PR ouverte";
  return "PR";
}

function PrLink({
  url,
  state,
  label,
}: {
  url: string;
  state?: string | null;
  label?: string;
}) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
      title={url}
      className="inline-flex items-center gap-0.5 rounded border border-sky-500/30 bg-sky-500/10 px-1.5 py-0.5 text-[11px] font-medium text-sky-300 no-underline hover:border-sky-400/50 hover:text-sky-200"
    >
      <GitPullRequest size={11} />
      {label ?? prLabel(state)}
    </a>
  );
}

const STATUS_LABELS: Record<string, string> = {
  pending: "En file",
  running: "En cours",
  done: "Terminé",
  failed: "Échec",
  cancelled: "Annulé",
  waiting: "En attente",
};

function MissionRow({ mission }: { mission: BoardMission }) {
  const label =
    mission.outcome_label ??
    (mission.waiting_on
      ? mission.waiting_on === "email"
        ? "E-mail"
        : mission.waiting_on === "operator"
          ? "Opérateur"
          : mission.waiting_on === "message"
            ? "Reprise"
            : "Sources"
      : STATUS_LABELS[mission.status ?? ""] ?? mission.status ?? "—");
  const tone = mission.outcome
    ? outcomeText(mission.outcome)
    : mission.waiting_on
      ? waitingText(mission.waiting_on)
      : "text-slate-400";
  return (
    <li className="flex items-baseline justify-between gap-2 text-[12px]">
      <span
        className="min-w-0 truncate text-slate-300"
        title={`Mission de source #${mission.task_id ?? "?"}${
          mission.source_id ? ` · ${mission.source_id}` : ""
        } — voir L’Atelier${
          mission.evidence_summary ? ` · ${mission.evidence_summary}` : ""
        }`}
      >
        Mission #{mission.task_id ?? "?"}
        {mission.source_id ? ` · ${mission.source_id}` : ""}
      </span>
      <span
        className={`flex shrink-0 items-center gap-1.5 whitespace-nowrap ${tone}`}
      >
        {mission.pr_url ? (
          <PrLink url={mission.pr_url} state={mission.pr_state} />
        ) : null}
        <span>{label}</span>
      </span>
    </li>
  );
}

function ResolutionRow({ resolution }: { resolution: BoardResolution }) {
  const label =
    resolution.outcome_label ??
    STATUS_LABELS[resolution.status] ??
    resolution.status;
  const tone =
    resolution.outcome
      ? outcomeText(resolution.outcome)
      : resolution.status === "waiting"
        ? waitingText("operator")
        : "text-slate-400";
  return (
    <li className="flex items-baseline justify-between gap-2 text-[12px]">
      <span
        className="min-w-0 truncate text-slate-300"
        title={`Résolution #${resolution.task_id} · ${resolution.title} — voir Le Résolveur`}
      >
        #{resolution.task_id} · {resolution.title}
      </span>
      <span className={`shrink-0 whitespace-nowrap ${tone}`}>{label}</span>
    </li>
  );
}

export const BoardCard = memo(function BoardCard({
  card,
  onOpen,
  showAgent = false,
}: {
  card: BoardCardModel;
  onOpen?: (card: BoardCardModel) => void;
  showAgent?: boolean;
}) {
  const waiting = card.waiting ?? [];
  const deps = card.kind === "resolution" ? card.missions : card.resolutions;
  const visibleDeps = deps.slice(0, 2);
  const hiddenDeps = deps.length - visibleDeps.length;
  const currentAgent = card.current_agent ?? card.agent;

  return (
    <article
      role={onOpen ? "button" : undefined}
      tabIndex={onOpen ? 0 : undefined}
      onClick={(event) => {
        if (!onOpen) return;
        event.currentTarget.focus();
        onOpen(card);
      }}
      onKeyDown={(event) => {
        if (!onOpen) return;
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onOpen(card);
        }
      }}
      className={`group obs-cv-board obs-lift rounded-lg border border-ink-700/80 bg-ink-850/95 p-3 transition hover:border-sky-500/40 hover:bg-ink-800 focus-visible:border-sky-500/50  ${
        onOpen ? "cursor-pointer" : ""
      }`}
    >
      <div className="flex items-start gap-2.5">
        <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center text-slate-400 transition-colors group-hover:text-slate-300">
          {card.kind === "resolution" ? (
            <ScanSearch size={13} strokeWidth={1.8} />
          ) : (
            <Boxes size={13} strokeWidth={1.8} />
          )}
        </span>
        <div className="min-w-0 flex-1">
          <h3
            className="line-clamp-3 text-[13px] font-medium leading-snug text-slate-100"
            title={card.title}
          >
            {card.title}
          </h3>
          {card.subtitle ? (
            <p
              className="mt-0.5 truncate text-[12px] text-slate-400"
              title={card.subtitle}
            >
              {card.subtitle}
            </p>
          ) : null}

          <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[12px]">
            {card.outcome_label ? (
              <span
                className={`inline-flex items-center gap-1 font-semibold ${outcomeText(
                  card.outcome,
                )}`}
                title={card.evidence_summary || undefined}
              >
                <span className="h-1.5 w-1.5 rounded-full bg-current transition-transform group-hover:scale-125" />
                {card.outcome_label}
              </span>
            ) : null}
            {card.pr_url && !waiting.some((item) => item.pr_open) ? (
              <PrLink url={card.pr_url} state={card.pr_state} />
            ) : null}
            {waiting.map((item) => (
              <span
                key={item.type}
                className={`inline-flex items-center gap-1 ${waitingText(
                  item.type,
                )}`}
                title={item.detail || undefined}
              >
                <WaitingIcon type={item.type} />
                {item.label}
                {item.pr_open && item.pr_url ? (
                  <PrLink
                    url={item.pr_url}
                    state={item.pr_state}
                    label={item.badge ?? "PR en revue"}
                  />
                ) : null}
              </span>
            ))}
            {card.kind === "resolution" && (card.source_count ?? 0) > 0 ? (
              <span className="text-slate-400">
                {card.source_count} source{(card.source_count ?? 0) > 1 ? "s" : ""}
              </span>
            ) : null}
            {showAgent && currentAgent ? (
              <span className="inline-flex items-center gap-1 text-slate-400">
                <span
                  className="h-1.5 w-1.5 rounded-full transition-transform group-hover:scale-125"
                  style={{ background: agentColor(currentAgent) }}
                />
                {agentLabel(currentAgent)}
              </span>
            ) : null}
          </div>
        </div>
      </div>

      {deps.length > 0 ? (
        <div className="mt-2.5">
          <div className="text-[11.5px] font-medium text-slate-400">
            {card.kind === "resolution"
              ? "Missions de source demandées"
              : "Résolutions liées"}{" "}
            · {deps.length}
          </div>
          <ul className="mt-1 space-y-0.5">
            {visibleDeps.map((dependency, index) =>
              card.kind === "resolution" ? (
                <MissionRow
                  key={`${(dependency as BoardMission).task_id}-${index}`}
                  mission={dependency as BoardMission}
                />
              ) : (
                <ResolutionRow
                  key={(dependency as BoardResolution).task_id}
                  resolution={dependency as BoardResolution}
                />
              ),
            )}
          </ul>
          {hiddenDeps > 0 ? (
            <div className="mt-0.5 text-[11.5px] text-slate-400">
              +{hiddenDeps} autre{hiddenDeps > 1 ? "s" : ""}
            </div>
          ) : null}
        </div>
      ) : null}

      <footer className="mt-2.5 flex items-center justify-between text-[11.5px] text-slate-400">
        <span>
          {card.kind === "resolution" ? "résolution" : "mission"} #{card.task_id}
        </span>
        <span
          className="inline-flex items-center gap-1"
          title={onOpen ? "Ouvrir la session" : card.updated_at}
        >
          {relativeTime(card.updated_at)}
          {onOpen ? (
            <PanelRight
              size={12}
              className="obs-nudge text-slate-400 transition-colors group-hover:text-sky-300 group-focus-visible:text-sky-300"
            />
          ) : null}
        </span>
      </footer>
    </article>
  );
});
