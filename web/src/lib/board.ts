export type BoardId = "resolver" | "atelier";
export type ColumnId = "queued" | "running" | "waiting" | "done" | "failed";
export type WaitingType = "operator" | "sources" | "email" | "message";

export interface BoardWaiting {
  type: WaitingType;
  label: string;
  detail?: string;
  pr_open?: boolean;
  pr_url?: string | null;
  pr_state?: string | null;
  badge?: string | null;
}

export interface BoardMission {
  task_id: number | null;
  request_id?: number | null;
  source_id?: string | null;
  status: string | null;
  request_status?: string | null;
  column?: ColumnId | null;
  waiting_on?: WaitingType | null;
  outcome?: string | null;
  outcome_label?: string | null;
  pr_url?: string | null;
  pr_state?: string | null;
  evidence?: Record<string, unknown> | null;
  evidence_summary?: string | null;
  agent?: string | null;
}

export interface BoardResolution {
  task_id: number;
  title: string;
  segment_id: string;
  status: string;
  outcome?: string | null;
  outcome_label?: string | null;
}

export interface BoardCard {
  id: string;
  kind: "resolution" | "mission";
  task_id: number;
  title: string;
  subtitle: string;
  source_id?: string | null;
  agent: string | null;
  current_agent: string | null;
  agents: string[];
  status: string;
  column: ColumnId;
  waiting_on: WaitingType | null;
  waiting: BoardWaiting[];
  outcome: string | null;
  outcome_label: string | null;
  pr_url?: string | null;
  pr_state?: string | null;
  evidence?: Record<string, unknown> | null;
  evidence_summary?: string | null;
  created_at: string;
  updated_at: string;
  request_count: number | null;
  source_count: number | null;
  missions: BoardMission[];
  resolutions: BoardResolution[];
  links: {
    session: string;
    resolver_requests: number[];
    missions?: number[];
    resolutions?: number[];
  };
}

export interface BoardSummaryItem {
  key: string;
  label: string;
  count: number;
}

export interface BoardColumn {
  id: ColumnId;
  label: string;
  count: number;
  summary: BoardSummaryItem[];
  cards: BoardCard[];
}

export interface BoardTemporaryFlag {
  source_id: string;
  name?: string | null;
  reason: string;
  until: string | null;
  temporary: boolean;
}

export interface BoardSource {
  id: string;
  name?: string | null;
  enabled: boolean;
  aliases: string[];
  profile_of?: string | null;
  state: string | null;
  failure_count: number;
  last_error?: string | null;
  temporary_flag?: BoardTemporaryFlag | null;
}

export interface BoardResponse {
  board: BoardId;
  generated_at: string;
  temporary_flags?: BoardTemporaryFlag[];
  sources?: BoardSource[];
  columns: BoardColumn[];
  cards?: BoardCard[];
}

export async function fetchBoard(board: BoardId): Promise<BoardResponse> {
  const response = await fetch(`/api/obs/tasks?board=${board}&compact=1`);
  if (!response.ok) throw new Error(`board: HTTP ${response.status}`);
  return (await response.json()) as BoardResponse;
}

export const BOARD_LABELS: Record<BoardId, string> = {
  resolver: "Le Résolveur",
  atelier: "L’Atelier",
};

export const COLUMN_HINTS: Record<BoardId, Record<ColumnId, string>> = {
  resolver: {
    queued: "résolutions importées",
    running: "session résolveur active",
    waiting: "opérateur ou sources",
    done: "verdicts rendus",
    failed: "technique, budget, annulation",
  },
  atelier: {
    queued: "missions codeur/navigateur créées",
    running: "session codeur ou navigateur active",
    waiting: "opérateur, e-mail ou sources",
    done: "missions traitées",
    failed: "échec ou annulation",
  },
};

export const WAITING_LABELS: Record<WaitingType, string> = {
  operator: "Opérateur",
  sources: "Sources",
  email: "E-mail",
  message: "Reprise",
};

export const WAITING_CLASSES: Record<WaitingType, string> = {
  operator: "border-amber-500/30 bg-amber-500/10 text-amber-300",
  sources: "border-pink-500/30 bg-pink-500/10 text-pink-300",
  email: "border-sky-500/30 bg-sky-500/10 text-sky-300",
  message: "border-violet-500/30 bg-violet-500/10 text-violet-300",
};

export const OUTCOME_CLASSES: Record<string, string> = {
  match: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  partial: "border-teal-500/30 bg-teal-500/10 text-teal-300",
  no_match: "border-slate-600 bg-slate-600/10 text-slate-400",
  ambiguous: "border-orange-500/30 bg-orange-500/10 text-orange-300",
  added: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  covered: "border-teal-500/30 bg-teal-500/10 text-teal-300",
  refused: "border-slate-600 bg-slate-600/10 text-slate-400",
  no_access: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  abandoned: "border-orange-500/30 bg-orange-500/10 text-orange-300",
  failed: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  technique: "border-rose-500/30 bg-rose-500/10 text-rose-300",
  budget: "border-red-800/50 bg-red-900/20 text-red-300",
  cancelled: "border-slate-600 bg-slate-600/10 text-slate-400",
};

export function outcomeClass(outcome: string | null | undefined): string {
  return OUTCOME_CLASSES[outcome ?? ""] ?? "border-ink-600 bg-ink-700/40 text-slate-400";
}

export function waitingClass(type: WaitingType | null | undefined): string {
  return type ? WAITING_CLASSES[type] : "border-ink-600 bg-ink-700/40 text-slate-400";
}

export const AGENT_COLORS: Record<string, string> = {
  resolver: "#be185d",
  browser: "#0369a1",
  coder: "#4f46e5",
  orchestrator: "#1d4ed8",
  operator: "#92400e",
  system: "#6f6557",
};

export function agentColor(agent: string | null | undefined): string {
  return AGENT_COLORS[agent ?? ""] ?? "#6f6557";
}

export function agentLabel(agent: string | null | undefined): string {
  if (agent === "resolver") return "Résolveur";
  if (agent === "coder") return "Codeur";
  if (agent === "browser") return "Navigateur";
  return agent ?? "—";
}

export function relativeTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const seconds = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
  if (seconds < 45) return "à l’instant";
  if (seconds < 90) return "il y a 1 min";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `il y a ${minutes} min`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `il y a ${hours} h`;
  const days = Math.round(hours / 24);
  return `il y a ${days} j`;
}
