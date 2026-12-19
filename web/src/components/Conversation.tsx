import { Fragment, memo, useEffect, useMemo, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertTriangle,
  ArrowDown,
  Check,
  ChevronDown,
  ChevronRight,
  Compass,
  Database,
  Eye,
  FileCode2,
  Flag,
  GitPullRequest,
  Image as ImageIcon,
  Inbox,
  MessagesSquare,
  RotateCcw,
  Scale,
  ScrollText,
  Search,
  Terminal,
  UserRound,
  Wrench,
  X,
  type LucideIcon,
} from "lucide-react";

import { agentColor, agentLabel } from "../lib/board";
import {
  describeResult,
  describeTool,
  parseJson,
  toolText,
} from "../lib/describe";
import { isRenderable, summarize } from "../lib/events";
import { dayLabel, formatTime } from "../lib/format";
import type { ObsEvent } from "../lib/types";

const TOOL_TITLES: Record<string, string> = {
  browser: "Navigation",
  finish: "Fin de mission",
  read_file: "Lecture",
  write_file: "Écriture",
  edit_file: "Modification",
  list_files: "Liste des fichiers",
  grep: "Recherche",
  glob: "Recherche de fichiers",
  shell: "Commande",
  catalog_search: "Recherche catalogue",
  catalog_inventory: "Inventaire des sources",
  catalog_toggle: "Périmètre de recherche",
  source_search: "Recherche de sources",
  web_research: "Recherche web",
  probe_source: "Sonde de source",
  request_source: "Demande de source",
  preview_candidate: "Aperçu candidat",
  record_illustration: "Illustration",
  record_result: "Verdict",
  ask_operator: "Question opérateur",
  wait_for_sources: "Attente de sources",
  send_message: "Message",
  read_messages: "Messages",
};

const FIELD_LABELS: Record<string, string> = {
  query: "Requête",
  q: "Requête",
  keywords: "Mots-clés",
  brief: "Contexte",
  date_from: "Depuis",
  date_to: "Jusqu'à",
  document_type: "Type de document",
  status: "Statut",
  evidence: "Preuve",
  asset_id: "Asset",
  source_id: "Source",
  source_ids: "Sources",
  source_name: "Source",
  url: "URL",
  api_url: "API",
  code: "Code",
  command: "Commande",
  path: "Chemin",
  name: "Nom",
  limit: "Limite",
  question: "Question",
  reason: "Raison",
  title: "Titre",
  type: "Type",
  from: "De",
  to: "À",
  subject: "Sujet",
};

function humanize(value: string): string {
  const words = value.replace(/[_-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : "Outil";
}

function toolTitle(name: string): string {
  return TOOL_TITLES[name.toLowerCase()] ?? humanize(name);
}

function fieldLabel(key: string): string {
  return FIELD_LABELS[key] ?? humanize(key);
}

function clip(text: string, limit = 220): string {
  const oneLine = text.replace(/\s+/g, " ").trim();
  return oneLine.length > limit ? `${oneLine.slice(0, limit)}…` : oneLine;
}

function pretty(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value !== "string") {
    try {
      return JSON.stringify(value, null, 2) ?? String(value);
    } catch {
      return String(value);
    }
  }
  const text = value.trim();
  if (!text) return "";
  try {
    return JSON.stringify(JSON.parse(text), null, 2);
  } catch {
    return text;
  }
}

function dayKey(ts: string): string {
  const date = new Date(ts);
  return Number.isNaN(date.getTime()) ? ts.slice(0, 10) : date.toDateString();
}

function compactUrl(url: string): string {
  return url.replace(/^https?:\/\//, "");
}

/** One-line summary for a collapsed tool row. Known tool arguments win over
 *  raw JSON so the row says what happened, not what the payload looked like. */
function toolSummary(name: string, args: unknown): string {
  const steps = describeTool(name, args).steps;
  if (steps.length) return clip(steps.slice(0, 2).join(" · "), 110);

  const parsed = parseJson(args);
  const object =
    parsed && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  if (object) {
    if (typeof object.query === "string") return `« ${clip(object.query, 100)} »`;
    if (typeof object.url === "string") return clip(compactUrl(object.url), 110);
    if (typeof object.command === "string") {
      return clip(object.command, 110);
    }
    if (typeof object.path === "string") return clip(object.path, 110);
    if (typeof object.status === "string") {
      const evidence =
        typeof object.evidence === "string"
          ? ` · ${clip(object.evidence, 80)}`
          : "";
      return clip(`${object.status}${evidence}`, 110);
    }
    if (Array.isArray(object.source_ids)) {
      const ids = object.source_ids.map(String);
      return `${ids.length} source${ids.length > 1 ? "s" : ""} · ${ids
        .slice(0, 3)
        .join(", ")}`;
    }
    if (typeof object.source_name === "string") return object.source_name;
    if (typeof object.source_id === "string") return object.source_id;
    if (typeof object.asset_id === "string") return object.asset_id;
    if (typeof object.question === "string") return clip(object.question, 110);
  }
  return clip(pretty(args), 110);
}

/** Does this event belong to the agent's session view? Mailbox messages are
 *  kept on both sides so the conversation context stays readable. */
function eventMatchesAgent(event: ObsEvent, agent: string): boolean {
  if (event.actor === agent) return true;
  const payload = event.payload ?? {};
  if (event.kind === "mailbox.message") {
    return payload.from === agent || payload.to === agent;
  }
  if (event.kind === "task.status" || event.kind === "activation.returned") {
    return payload.agent === agent;
  }
  return false;
}

interface ToolItem {
  call: ObsEvent;
  name: string;
  results: ObsEvent[];
}

type Block =
  | { kind: "message"; event: ObsEvent; text: string }
  | { kind: "mail"; event: ObsEvent; text: string }
  | { kind: "brief"; event: ObsEvent; text: string }
  | { kind: "tool"; item: ToolItem }
  | { kind: "tools"; items: ToolItem[] }
  | { kind: "system"; event: ObsEvent };

function buildBlocks(events: ObsEvent[]): Block[] {
  const renderable = events.filter(isRenderable);
  const blocks: Block[] = [];
  const briefed = new Set<string>();
  for (let index = 0; index < renderable.length; index += 1) {
    const event = renderable[index];
    if (event.kind === "activation.start") {
      const text = String(event.payload?.objective ?? "").trim();
      const who = String(event.payload?.agent ?? event.actor ?? "");
      if (text && !briefed.has(who)) {
        briefed.add(who);
        blocks.push({ kind: "brief", event, text });
      }
      continue;
    }
    if (event.kind === "llm.call") {
      const text = String(event.payload?.text ?? "").trim();
      if (text) blocks.push({ kind: "message", event, text });
      continue;
    }
    if (event.kind === "mailbox.message") {
      const text = String(
        event.payload?.body ?? event.payload?.preview ?? "",
      ).trim();
      if (text) blocks.push({ kind: "mail", event, text });
      continue;
    }
    if (event.kind === "tool.call") {
      const items: ToolItem[] = [];
      let cursor = index;
      while (
        cursor < renderable.length &&
        renderable[cursor].kind === "tool.call"
      ) {
        const call = renderable[cursor];
        const results: ObsEvent[] = [];
        let next = cursor + 1;
        while (
          next < renderable.length &&
          renderable[next].kind === "tool.result"
        ) {
          results.push(renderable[next]);
          next += 1;
        }
        items.push({
          call,
          name: String(call.payload?.name ?? "outil"),
          results,
        });
        cursor = next;
      }
      if (items.length === 1) blocks.push({ kind: "tool", item: items[0] });
      else blocks.push({ kind: "tools", items });
      index = cursor - 1;
      continue;
    }
    if (event.kind === "tool.result") {
      blocks.push({
        kind: "tool",
        item: {
          call: event,
          name: String(event.payload?.name ?? "outil"),
          results: [event],
        },
      });
      continue;
    }
    blocks.push({ kind: "system", event });
  }
  return blocks;
}

function blockEvent(block: Block): ObsEvent {
  if (block.kind === "tool") return block.item.call;
  if (block.kind === "tools") return block.items[0].call;
  return block.event;
}

function blockEventIds(block: Block): number[] {
  if (block.kind === "tool") {
    return [
      block.item.call.id,
      ...block.item.results.map((result) => result.id),
    ];
  }
  if (block.kind === "tools") {
    return block.items.flatMap((item) => [
      item.call.id,
      ...item.results.map((result) => result.id),
    ]);
  }
  return [blockEvent(block).id];
}

function findEventElement(eventId: number): HTMLElement | null {
  return (
    document.getElementById(`obs-event-${eventId}`) ??
    document.querySelector<HTMLElement>(`[data-event-ids~="${eventId}"]`)
  );
}

function isErrorEvent(event: ObsEvent): boolean {
  return Boolean(
    event.payload?.error ||
      (event.kind === "task.status" &&
        ["failed", "cancelled"].includes(String(event.payload?.to ?? "")) &&
        event.payload?.note),
  );
}

function DayLine({ ts }: { ts: string }) {
  return (
    <div className="flex items-center gap-3 py-2" role="separator">
      <span className="h-px flex-1 bg-ink-800/80" />
      <span className="text-[11.5px] font-medium text-slate-400">
        {dayLabel(ts)}
      </span>
      <span className="h-px flex-1 bg-ink-800/80" />
    </div>
  );
}

function briefHeadline(text: string): string {
  const lines = text
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  const phrase = lines.find((line) => /^phrase\s*:/i.test(line));
  if (phrase) return phrase.replace(/^phrase\s*:\s*/i, "");
  return lines[0] ?? "";
}

/** The mission prompt sent to the agent: shown at the top of the session so
 *  the reader sees what the resolution was asked to illustrate. */
function BriefRow({ event, text }: { event: ObsEvent; text: string }) {
  const [open, setOpen] = useState(false);
  const headline = briefHeadline(text);
  return (
    <article className="rounded-lg border border-sky-500/20 bg-sky-500/[0.04] px-3.5 py-3 transition-colors hover:border-sky-500/35">
      <button
        onClick={() => setOpen((value) => !value)}
        className="group flex w-full items-start gap-2.5 text-left"
        aria-expanded={open}
      >
        <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center text-sky-300/80">
          <ScrollText size={13} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-[11.5px]">
            <span className="font-medium text-slate-300">Mission</span>
            <span className="text-slate-400">{agentLabel(event.actor ?? "system")}</span>
            <time className="font-mono text-[11px] tabular-nums text-slate-400">
              {formatTime(event.ts)}
            </time>
            <span className="text-[11px] text-slate-400">
              {open ? "consigne complète" : "consigne d’origine"}
            </span>
          </span>
          {open ? (
            <span className="mt-1.5 block whitespace-pre-wrap text-[12.5px] leading-relaxed text-slate-300">
              {text}
            </span>
          ) : (
            <span className="mt-1 block text-[13px] leading-snug text-slate-200">
              {clip(headline, 320)}
            </span>
          )}
        </span>
        <span className="mt-0.5 shrink-0 text-slate-400">
          <span className="obs-nudge inline-flex">{open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>
        </span>
      </button>
    </article>
  );
}

function MessageRow({ event, text }: { event: ObsEvent; text: string }) {
  const agent = event.actor ?? "system";
  return (
    <article className="rounded-lg border border-ink-700/50 bg-ink-900/20 px-3.5 py-3 transition-colors hover:border-ink-600/70">
      <div className="mb-1 flex items-baseline gap-2 text-[11.5px]">
        <span
          className="h-1.5 w-1.5 shrink-0 rounded-full"
          style={{ background: agentColor(agent) }}
        />
        <span className="font-medium text-slate-400">{agentLabel(agent)}</span>
        <time className="font-mono text-[11px] tabular-nums text-slate-400">
          {formatTime(event.ts)}
        </time>
      </div>
      <div className="md border-l border-ink-800/70 pl-4">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
      </div>
    </article>
  );
}

function MailRow({ event, text }: { event: ObsEvent; text: string }) {
  const from = String(event.payload?.from ?? event.actor ?? "agent");
  const to = String(event.payload?.to ?? "agent");
  const operator = from === "operator" || to === "operator";
  return (
    <article
      className={`rounded-lg border px-3.5 py-3 transition-colors ${
        operator
          ? "border-amber-500/25 bg-amber-500/5"
          : "border-ink-700/60 bg-ink-850/40"
      }`}
    >
      <div className="flex items-center gap-2 text-[11.5px]">
        <Inbox
          size={12}
          className={operator ? "text-amber-300/80" : "text-slate-400"}
        />
        <span className="font-medium text-slate-400">
          {agentLabel(from)} <span className="text-slate-400">→</span>{" "}
          {agentLabel(to)}
        </span>
        <time className="ml-auto font-mono text-[11px] tabular-nums text-slate-400">
          {formatTime(event.ts)}
        </time>
      </div>
      <div className="md mt-2">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
      </div>
    </article>
  );
}

interface FieldRow {
  label: string;
  value: unknown;
}

function rowsFrom(value: unknown, fallbackLabel: string): FieldRow[] {
  const parsed = typeof value === "string" ? parseJson(value) : value;
  if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
    return Object.entries(parsed as Record<string, unknown>).map(
      ([key, item]) => ({ label: fieldLabel(key), value: item }),
    );
  }
  if (value === null || value === undefined || value === "") return [];
  return [{ label: fallbackLabel, value }];
}

function CellValue({ value }: { value: unknown }) {
  if (value === null || value === undefined || value === "") {
    return <span className="text-slate-500">—</span>;
  }
  if (typeof value === "string") {
    if (value.includes("\n") || value.length > 120) {
      return (
        <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-slate-200">
          {value}
        </pre>
      );
    }
    return (
      <span className="font-mono text-[11.5px] text-slate-200">{value}</span>
    );
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return (
      <span className="font-mono text-[11.5px] text-slate-200">
        {String(value)}
      </span>
    );
  }
  return (
    <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-slate-200">
      {pretty(value)}
    </pre>
  );
}

function ToolTable({ item }: { item: ToolItem }) {
  const resultText = useMemo(
    () =>
      item.results
        .map((result) => toolText(result.payload?.preview))
        .filter((text) => text.trim())
        .join("\n\n"),
    [item.results],
  );
  const resultInfo = useMemo(
    () =>
      item.results[0]
        ? describeResult(item.results[0].payload?.preview)
        : null,
    [item.results],
  );
  const error = resultInfo?.kind === "error";
  const argsRows = rowsFrom(item.call.payload?.args, "Arguments");
  const resultRows = rowsFrom(resultText, "Texte");

  return (
    <table className="w-full table-fixed border-collapse text-[11.5px]">
      <colgroup>
        <col className="w-[28%]" />
        <col className="w-[72%]" />
      </colgroup>
      <thead>
        <tr className="border-b border-ink-700/50 text-left text-[11px] text-slate-400">
          <th scope="col" className="pb-1.5 pr-3 font-medium">
            Champ
          </th>
          <th scope="col" className="pb-1.5 font-medium">
            Valeur
          </th>
        </tr>
      </thead>
      <tbody>
        <tr className="border-b border-ink-700/30">
          <th
            scope="row"
            className="py-1.5 pr-3 align-top text-left font-medium text-slate-400"
          >
            Outil
          </th>
          <td className="py-1.5 align-top text-slate-200">
            <span className="font-medium">{toolTitle(item.name)}</span>{" "}
            <span className="font-mono text-[11px] text-slate-400">
              {item.name}
            </span>
          </td>
        </tr>
        <tr className="border-b border-ink-700/30">
          <th
            scope="row"
            className="py-1.5 pr-3 align-top text-left font-medium text-slate-400"
          >
            État
          </th>
          <td className="py-1.5 align-top">
            <span
              className={
                error
                  ? "text-rose-300"
                  : item.results.length
                    ? "text-emerald-300"
                    : "text-slate-400"
              }
            >
              {error
                ? "erreur"
                : item.results.length
                  ? "succès"
                  : "sans sortie"}
            </span>
            {error && resultInfo?.error ? (
              <span className="ml-2 text-rose-200/80">
                {resultInfo.error}
              </span>
            ) : null}
          </td>
        </tr>

        <tr className="border-t border-ink-700/50 bg-ink-800/50">
          <th
            scope="rowgroup"
            colSpan={2}
            className="pb-1 pt-1.5 text-left text-[11px] font-medium uppercase tracking-[0.08em] text-slate-300"
          >
            Entrée
            {argsRows.length ? (
              <span className="ml-1 font-normal normal-case tracking-normal text-slate-400">
                · {argsRows.length} champ{argsRows.length > 1 ? "s" : ""}
              </span>
            ) : null}
          </th>
        </tr>
        {argsRows.length ? (
          argsRows.map((row) => (
            <tr key={`arg-${row.label}`} className="border-b border-ink-700/30">
              <th
                scope="row"
                className="py-1.5 pr-3 align-top text-left font-medium text-slate-400"
              >
                {row.label}
              </th>
              <td className="py-1.5 align-top">
                <CellValue value={row.value} />
              </td>
            </tr>
          ))
        ) : (
          <tr>
            <td colSpan={2} className="py-1.5 text-slate-500">
              Aucun argument.
            </td>
          </tr>
        )}

        <tr className="border-t border-ink-700/50 bg-ink-800/50">
          <th
            scope="rowgroup"
            colSpan={2}
            className="pb-1 pt-1.5 text-left text-[11px] font-medium uppercase tracking-[0.08em] text-slate-300"
          >
            Sortie
          </th>
        </tr>
        {resultRows.length ? (
          resultRows.map((row) => (
            <tr key={`result-${row.label}`} className="border-b border-ink-700/30">
              <th
                scope="row"
                className="py-1.5 pr-3 align-top text-left font-medium text-slate-400"
              >
                {row.label}
              </th>
              <td className="py-1.5 align-top">
                <CellValue value={row.value} />
              </td>
            </tr>
          ))
        ) : (
          <tr>
            <td colSpan={2} className="py-1.5 text-slate-500">
              Aucune sortie.
            </td>
          </tr>
        )}
      </tbody>
    </table>
  );
}

function toolError(item: ToolItem): boolean {
  const result = item.results[0];
  return Boolean(
    result && describeResult(result.payload?.preview).kind === "error",
  );
}

function ToolGroup({ items }: { items: ToolItem[] }) {
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const labels = Array.from(new Set(items.map((item) => toolTitle(item.name))));
  const summary = labels.slice(0, 3).join(" · ");
  const first = items[0].call.ts;
  const last = items[items.length - 1].call.ts;

  const toggleRow = (id: number) => {
    setExpanded((previous) => {
      const next = new Set(previous);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  return (
    <div className="group rounded-md border border-ink-700/50 bg-ink-850/30 transition-colors hover:border-ink-600/60">
      <button
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-start gap-2.5 rounded-md px-2.5 py-2 text-left transition-colors hover:bg-ink-800/50"
        aria-expanded={open}
      >
        <span className="mt-0.5 grid h-5 w-5 shrink-0 place-items-center text-slate-400">
          <Wrench size={12} />
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="text-[12.5px] font-medium text-slate-200">
              {items.length} outils
            </span>
            {summary ? (
              <span className="truncate text-[12px] text-slate-400">
                {summary}
              </span>
            ) : null}
          </span>
          <span className="mt-0.5 block font-mono text-[11px] text-slate-400">
            {formatTime(first)} – {formatTime(last)}
          </span>
        </span>
        <span className="mt-0.5 shrink-0 text-slate-400">
          <span className="obs-nudge inline-flex">{open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>
        </span>
      </button>

      {open ? (
        <div className="border-t border-ink-700/40 p-2">
          <table className="w-full table-fixed border-collapse text-[11.5px]">
            <colgroup>
              <col className="w-[78%]" />
              <col className="w-[22%]" />
            </colgroup>
            <thead>
              <tr className="border-b border-ink-700/50 text-left text-[11px] text-slate-400">
                <th scope="col" className="pb-1.5 pr-2 font-medium">
                  Outil
                </th>
                <th scope="col" className="pb-1.5 text-right font-medium">
                  Heure
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => {
                const error = toolError(item);
                const rowOpen = expanded.has(item.call.id);
                return (
                  <Fragment key={item.call.id}>
                    <tr
                      className="group cursor-pointer border-b border-ink-700/30 align-top transition hover:bg-ink-800/40"
                      onClick={() => toggleRow(item.call.id)}
                    >
                      <td className="py-1.5 pr-2">
                        <button
                          onClick={(event) => {
                            event.stopPropagation();
                            toggleRow(item.call.id);
                          }}
                          className="flex w-full items-center gap-2 text-left transition hover:text-slate-100"
                          aria-expanded={rowOpen}
                        >
                          <ToolStatus
                            compact
                            error={error}
                            done={item.results.length > 0}
                          />
                          <span className="min-w-0 flex-1 truncate text-[12px] font-medium text-slate-200">
                            {toolTitle(item.name)}
                          </span>
                          <span className="obs-nudge inline-flex shrink-0 text-slate-400">
                            {rowOpen ? (
                              <ChevronDown size={12} />
                            ) : (
                              <ChevronRight size={12} />
                            )}
                          </span>
                        </button>
                      </td>
                      <td className="py-1.5 text-right font-mono text-[11px] tabular-nums text-slate-400">
                        {formatTime(item.call.ts)}
                      </td>
                    </tr>
                    {rowOpen ? (
                      <tr>
                        <td colSpan={2} className="pb-2 pt-1">
                          <ToolTable item={item} />
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      ) : null}
    </div>
  );
}

function ToolStatus({
  error,
  done,
  compact = false,
}: {
  error: boolean;
  done: boolean;
  compact?: boolean;
}) {
  const box = compact ? "h-3.5 w-3.5" : "h-4 w-4";
  const icon = compact ? 8 : 9;
  if (error) {
    return (
      <span
        className={`obs-pop grid ${box} shrink-0 place-items-center rounded-full border border-rose-500/30 bg-rose-500/10 text-rose-300 transition-transform group-hover:scale-110`}
        title="Erreur"
      >
        <X size={icon} strokeWidth={3} />
      </span>
    );
  }
  if (done) {
    return (
      <span
        className={`obs-pop grid ${box} shrink-0 place-items-center rounded-full border border-emerald-500/30 bg-emerald-500/10 text-emerald-300 transition-transform group-hover:scale-110`}
        title="Terminé"
      >
        <Check size={icon} strokeWidth={3} />
      </span>
    );
  }
  return (
    <span
      className={`obs-pop grid ${box} shrink-0 place-items-center rounded-full border border-ink-600 bg-ink-800/70 text-slate-400 transition-transform group-hover:scale-110`}
      title="En attente"
    >
      <span className="h-1 w-1 rounded-full bg-current" />
    </span>
  );
}

function ToolRow({ item }: { item: ToolItem }) {
  const [open, setOpen] = useState(false);
  const error = toolError(item);
  const summary = toolSummary(item.name, item.call.payload?.args);

  return (
    <div className="group">
      <button
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-start gap-2.5 rounded-md border border-ink-700/40 bg-ink-900/20 px-2 py-1.5 text-left transition hover:border-ink-600/70 hover:bg-ink-850/60"
        aria-expanded={open}
      >
        <span
          className={`mt-0.5 grid h-5 w-5 shrink-0 place-items-center rounded transition-colors ${
            error ? "text-rose-400" : "text-slate-400 group-hover:text-slate-300"
          }`}
        >
          {error ? <AlertTriangle size={12} /> : <Wrench size={12} />}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="text-[12.5px] font-medium text-slate-300">
              {toolTitle(item.name)}
            </span>
            {summary ? (
              <span className="truncate text-[12px] text-slate-400">
                {summary}
              </span>
            ) : null}
            {error ? (
              <span className="text-[11px] font-medium text-rose-400">
                erreur
              </span>
            ) : null}
          </span>
        </span>
        <time className="mt-0.5 shrink-0 font-mono text-[11px] tabular-nums text-slate-400">
          {formatTime(item.call.ts)}
        </time>
        <span className="mt-0.5 shrink-0">
          <ToolStatus error={error} done={item.results.length > 0} />
        </span>
        <span className="mt-0.5 shrink-0 text-slate-400">
          <span className="obs-nudge inline-flex">{open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</span>
        </span>
      </button>

      {open ? (
        <div className="mt-1 w-full rounded-md border border-ink-700/40 bg-ink-850/30 p-2.5">
          <ToolTable item={item} />
        </div>
      ) : null}
    </div>
  );
}

function ErrorRow({ event }: { event: ObsEvent }) {
  const summary = summarize(event);
  return (
    <div className="rounded-md border border-rose-500/20 bg-rose-500/5 px-3 py-2">
      <div className="flex items-baseline gap-2 text-[11.5px] font-medium text-rose-200">
        <span>{summary.title}</span>
        <time className="ml-auto font-mono text-[11px] tabular-nums text-rose-300/60">
          {formatTime(event.ts)}
        </time>
      </div>
      {summary.detail ? (
        <p className="mt-1 text-[11.5px] leading-relaxed text-rose-200/70">
          {clip(summary.detail, 400)}
        </p>
      ) : null}
    </div>
  );
}

const BlockRow = memo(function BlockRow({ block }: { block: Block }) {
  if (block.kind === "message") {
    return <MessageRow event={block.event} text={block.text} />;
  }
  if (block.kind === "mail") {
    return <MailRow event={block.event} text={block.text} />;
  }
  if (block.kind === "brief") {
    return <BriefRow event={block.event} text={block.text} />;
  }
  if (block.kind === "tool") {
    return <ToolRow item={block.item} />;
  }
  if (block.kind === "tools") {
    return <ToolGroup items={block.items} />;
  }
  return <ErrorRow event={block.event} />;
});

type ConversationStep = {
  key: string;
  label: string;
  Icon: LucideIcon;
  eventId: number;
  ts: string;
};

function buildConversationSteps(events: ObsEvent[]): ConversationStep[] {
  const steps: ConversationStep[] = [];
  const seen = new Set<string>();
  const add = (key: string, label: string, Icon: LucideIcon, event: ObsEvent) => {
    if (seen.has(key)) return;
    seen.add(key);
    steps.push({ key, label, Icon, eventId: event.id, ts: event.ts });
  };

  for (const event of events) {
    if (event.kind === "activation.start") {
      add("mission", "Mission", ScrollText, event);
    }
    if (event.kind !== "tool.call") continue;
    const name = String(event.payload?.name ?? "");
    switch (name) {
      case "catalog_toggle":
      case "catalog_search":
        add("search", "Recherche", Search, event);
        break;
      case "source_search":
      case "probe_source":
      case "request_source":
      case "wait_for_sources":
        add("sources", "Sources", Database, event);
        break;
      case "preview_candidate":
        add("preview", "Aperçu", Eye, event);
        break;
      case "ask_operator":
        add("operator", "Opérateur", UserRound, event);
        break;
      case "record_illustration":
        add("illustration", "Illustration", ImageIcon, event);
        break;
      case "record_result":
        add("verdict", "Verdict", Scale, event);
        break;
      case "read_file":
      case "list_files":
      case "grep":
      case "glob":
        add("explore", "Exploration", Search, event);
        break;
      case "write_file":
      case "edit_file":
        add("write", "Écriture", FileCode2, event);
        break;
      case "shell":
      case "run_lint":
      case "run_tests":
        add("check", "Vérification", Terminal, event);
        break;
      case "commit":
      case "push":
      case "open_pr":
        add("ship", "Livraison", GitPullRequest, event);
        break;
      case "browser":
        add("browse", "Navigation", Compass, event);
        break;
      case "finish":
        add("finish", "Fin", Flag, event);
        break;
      default:
        break;
    }
  }

  if (!seen.has("finish") && events.some((event) => event.kind === "activation.end")) {
    const last = events[events.length - 1];
    add("finish", "Fin", Flag, last);
  }
  return steps;
}

function StepRail({
  steps,
  live,
  activeKey,
  onGo,
}: {
  steps: ConversationStep[];
  live: boolean;
  activeKey: string | null;
  onGo: (step: ConversationStep) => void;
}) {
  if (steps.length < 2) return null;
  const activeIndex = steps.findIndex((step) => step.key === activeKey);
  return (
    <aside
      className="hidden w-40 shrink-0 border-l border-ink-800/70 bg-ink-900/35 px-3 py-4 md:block"
      aria-label="Grandes étapes de la session"
    >
      <div>
        <div className="flex items-baseline justify-between gap-2">
          <span className="text-[10px] font-medium uppercase tracking-[0.14em] text-slate-400">
            Étapes
          </span>
          <span className="font-mono text-[10px] tabular-nums text-slate-500">
            {steps.length}
          </span>
        </div>
        <ol className="relative mt-3 space-y-0.5 before:absolute before:bottom-2 before:left-[9px] before:top-2 before:w-px before:bg-ink-700/60">
          {steps.map((step, index) => {
            const active = step.key === activeKey;
            const done = index < activeIndex;
            const finalStep = step.key === "finish" && !live;
            return (
              <li key={step.key} className="relative">
                <button
                  onClick={() => onGo(step)}
                  className={`group flex w-full items-start gap-2 rounded-md px-1 py-1 text-left transition-colors hover:bg-ink-800/60 ${
                    active ? "bg-sky-500/[0.06]" : ""
                  }`}
                  title={`Aller à : ${step.label}`}
                  data-step-key={step.key}
                  data-event-id={step.eventId}
                  aria-current={active ? "step" : undefined}
                >
                  <span
                    className={`relative z-[1] grid h-5 w-5 shrink-0 place-items-center rounded-full border transition-transform group-hover:scale-105 ${
                      active
                        ? finalStep
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                          : "border-sky-500/40 bg-sky-500/15 text-sky-200"
                        : done
                          ? "border-ink-600 bg-ink-900 text-slate-400"
                          : "border-ink-700/70 bg-ink-950/30 text-slate-500"
                    } ${active && live ? "obs-live-dot text-sky-300" : ""}`}
                  >
                    <step.Icon size={10} />
                  </span>
                  <span className="min-w-0">
                    <span
                      className={`block truncate text-[11px] font-medium ${
                        active
                          ? finalStep
                            ? "text-emerald-300"
                            : "text-sky-200"
                          : done
                            ? "text-slate-300"
                            : "text-slate-500"
                      }`}
                    >
                      {step.label}
                    </span>
                    <time className="block font-mono text-[9px] tabular-nums text-slate-500">
                      {formatTime(step.ts)}
                    </time>
                  </span>
                </button>
              </li>
            );
          })}
        </ol>
      </div>
    </aside>
  );
}

function EmptyState({
  loading,
  error,
  onRetry,
  filter,
}: {
  loading?: boolean;
  error?: boolean;
  onRetry?: () => void;
  filter?: string | null;
}) {
  const target = filter ? agentLabel(filter).toLocaleLowerCase("fr") : null;
  return (
    <div className="flex min-h-[260px] flex-col items-center justify-center px-4 text-center">
      <span className="obs-float grid h-9 w-9 place-items-center rounded-lg border border-ink-700 text-slate-400">
        {error ? <AlertTriangle size={15} /> : <MessagesSquare size={15} />}
      </span>
      <p className="mt-3 text-[12.5px] font-medium text-slate-300">
        {loading
          ? "Chargement de la session…"
          : error
            ? "La session n’a pas pu être chargée."
            : target
              ? `Aucun message pour ${target}.`
              : "Aucun message pour l’instant."}
      </p>
      <p className="mt-1 max-w-xs text-[11.5px] leading-relaxed text-slate-400">
        {loading
          ? "Lecture de l’historique."
          : error
            ? "L’API observatoire n’a pas répondu."
            : target
              ? "Cette partie de la mission n’a rien produit."
              : "Cette session n’a encore rien produit."}
      </p>
      {error && onRetry ? (
        <button
          onClick={onRetry}
          className="obs-press mt-3 inline-flex items-center gap-1.5 rounded-md border border-ink-600 bg-ink-800 px-2.5 py-1 text-[11px] text-slate-300 transition hover:border-sky-500/40 hover:bg-ink-750 hover:text-sky-200"
        >
          <RotateCcw size={11} />
          Réessayer
        </button>
      ) : null}
    </div>
  );
}

export interface ConversationProps {
  events: ObsEvent[];
  agents?: string[];
  defaultAgent?: string | null;
  loading?: boolean;
  error?: boolean;
  onRetry?: () => void;
  /** Start at the bottom and follow new events (live sessions). Finished
   *  sessions open at the beginning so the mission prompt is in view. */
  follow?: boolean;
  /** Session is still running; lights the current step in the rail. */
  live?: boolean;
}

/** Read-only conversation: consecutive tool calls are grouped into one block,
 *  and every tool's input/output is shown as a field table. */
export function Conversation({
  events,
  agents = [],
  defaultAgent = null,
  loading = false,
  error = false,
  onRetry,
  follow = true,
  live = false,
}: ConversationProps) {
  const [visibleCount, setVisibleCount] = useState(400);
  const [stick, setStick] = useState(follow);
  const [agentFilter, setAgentFilter] = useState<string | null>(null);
  const [activeStep, setActiveStep] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const ready = useRef(false);
  const initialised = useRef(false);
  const stepRaf = useRef<number | null>(null);
  const navigating = useRef(false);
  const navigateTimer = useRef<number | null>(null);
  const navigateToken = useRef(0);

  const orderedAgents = useMemo(() => {
    const order: Record<string, number> = {
      coder: 0,
      browser: 1,
      resolver: 2,
    };
    return Array.from(new Set(agents.filter((value) => Boolean(value)))).sort(
      (a, b) => (order[a] ?? 99) - (order[b] ?? 99),
    );
  }, [agents]);
  const initialAgent = useMemo(() => {
    if (orderedAgents.length <= 1) return null;
    return defaultAgent && orderedAgents.includes(defaultAgent)
      ? defaultAgent
      : orderedAgents[0];
  }, [orderedAgents, defaultAgent]);
  const activeAgent =
    orderedAgents.length > 1 &&
    agentFilter &&
    orderedAgents.includes(agentFilter)
      ? agentFilter
      : initialAgent;
  const scoped = useMemo(
    () =>
      activeAgent
        ? events.filter((event) => eventMatchesAgent(event, activeAgent))
        : events,
    [events, activeAgent],
  );
  const shown = useMemo(
    () =>
      visibleCount >= scoped.length ? scoped : scoped.slice(-visibleCount),
    [scoped, visibleCount],
  );
  const blocks = useMemo(() => buildBlocks(shown), [shown]);
  const displayed = useMemo(
    () =>
      blocks.filter(
        (block) => block.kind !== "system" || isErrorEvent(block.event),
      ),
    [blocks],
  );
  const rows = useMemo(() => {
    let lastDay = "";
    return displayed.map((block) => {
      const event = blockEvent(block);
      const key = dayKey(event.ts);
      const separator = key !== lastDay;
      lastDay = key;
      return { block, event, separator };
    });
  }, [displayed]);

  useEffect(() => {
    ready.current = false;
    initialised.current = false;
    setVisibleCount(400);
    setStick(follow);
  }, [activeAgent, follow]);

  useEffect(() => {
    if (!displayed.length) return;
    if (stick) {
      const element = scroller.current;
      if (!element) return;
      const toBottom = () => {
        element.scrollTop = element.scrollHeight;
        ready.current = true;
      };
      toBottom();
      const frame = window.requestAnimationFrame(toBottom);
      const timer = window.setTimeout(toBottom, 80);
      return () => {
        window.cancelAnimationFrame(frame);
        window.clearTimeout(timer);
      };
    }
  }, [displayed.length, stick]);

  useEffect(() => {
    if (follow || initialised.current || !displayed.length) return;
    const element = scroller.current;
    if (!element) return;
    initialised.current = true;
    element.scrollTop = 0;
    ready.current = true;
  }, [displayed.length, follow]);

  const onScroll = () => {
    if (!ready.current) return;
    const element = scroller.current;
    if (!element) return;
    const distance =
      element.scrollHeight - element.scrollTop - element.clientHeight;
    if (!navigating.current) {
      setStick(distance < 90);
    }
    if (!navigating.current && stepRaf.current === null) {
      stepRaf.current = window.requestAnimationFrame(() => {
        stepRaf.current = null;
        updateActiveStep();
      });
    }
  };

  useEffect(
    () => () => {
      if (stepRaf.current !== null) {
        window.cancelAnimationFrame(stepRaf.current);
      }
      if (navigateTimer.current !== null) {
        window.clearTimeout(navigateTimer.current);
      }
    },
    [],
  );

  const hidden = scoped.length - shown.length;
  const steps = useMemo(() => buildConversationSteps(scoped), [scoped]);

  function updateActiveStep() {
    if (navigating.current) return;
    const element = scroller.current;
    if (!element || !steps.length) return;
    const atBottom =
      element.scrollHeight - element.scrollTop - element.clientHeight < 32;
    if (atBottom) {
      setActiveStep(steps[steps.length - 1].key);
      return;
    }
    const threshold =
      element.getBoundingClientRect().top + element.clientHeight * 0.5;
    let next = steps[0].key;
    for (const step of steps) {
      const target = findEventElement(step.eventId);
      if (!target) continue;
      if (target.getBoundingClientRect().top <= threshold) next = step.key;
      else break;
    }
    setActiveStep((current) => (current === next ? current : next));
  }

  useEffect(() => {
    if (!steps.length) {
      setActiveStep(null);
      return;
    }
    setActiveStep((current) =>
      current && steps.some((step) => step.key === current)
        ? current
        : steps[0].key,
    );
    const frame = window.requestAnimationFrame(updateActiveStep);
    return () => window.cancelAnimationFrame(frame);
  }, [steps, displayed.length]);

  function endNavigation(token: number) {
    if (token !== navigateToken.current) return;
    navigating.current = false;
    if (navigateTimer.current !== null) {
      window.clearTimeout(navigateTimer.current);
      navigateTimer.current = null;
    }
    const element = scroller.current;
    if (!element) return;
    const distance =
      element.scrollHeight - element.scrollTop - element.clientHeight;
    setStick(distance < 90);
    updateActiveStep();
  }

  function watchScrollSettle(token: number) {
    const element = scroller.current;
    if (!element) return;
    let last = element.scrollTop;
    let stable = 0;
    let frames = 0;
    const tick = () => {
      if (token !== navigateToken.current) return;
      const current = element.scrollTop;
      if (Math.abs(current - last) < 0.5) stable += 1;
      else stable = 0;
      last = current;
      frames += 1;
      if (stable >= 8 || frames > 240) {
        endNavigation(token);
        return;
      }
      window.requestAnimationFrame(tick);
    };
    window.requestAnimationFrame(tick);
  }

  const goToStep = (step: ConversationStep) => {
    const behavior: ScrollBehavior = window.matchMedia(
      "(prefers-reduced-motion: reduce)",
    ).matches
      ? "auto"
      : "smooth";
    setStick(false);
    setActiveStep(step.key);
    navigating.current = true;
    const token = ++navigateToken.current;
    if (navigateTimer.current !== null) {
      window.clearTimeout(navigateTimer.current);
    }
    navigateTimer.current = window.setTimeout(
      () => endNavigation(token),
      5000,
    );
    watchScrollSettle(token);
    const target = findEventElement(step.eventId);
    if (target) {
      target.scrollIntoView({ behavior, block: "center" });
      return;
    }
    const element = scroller.current;
    if (element) {
      element.scrollTo({ top: element.scrollHeight, behavior });
    }
  };

  return (
    <section
      className="relative flex min-h-0 flex-1 flex-col bg-ink-900"
      aria-label="Conversation de la session"
    >
      {orderedAgents.length > 1 ? (
        <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-ink-800/60 px-4 py-2 sm:px-6">
          <span className="text-[11px] font-medium text-slate-400">Session</span>
          <div className="inline-flex items-center gap-0.5 rounded-md border border-ink-700 bg-ink-900 p-0.5">
            {orderedAgents.map((option) => {
              const active = activeAgent === option;
              return (
                <button
                  key={option}
                  onClick={() => setAgentFilter(option)}
                  className={`obs-press inline-flex min-h-6 items-center rounded px-2 py-0.5 text-[11px] font-medium transition ${
                    active
                      ? "bg-sky-500/15 text-sky-200 ring-1 ring-inset ring-sky-500/30"
                      : "text-slate-400 hover:bg-ink-800 hover:text-slate-200"
                  }`}
                  aria-pressed={active}
                >
                  {agentLabel(option)}
                </button>
              );
            })}
          </div>
        </div>
      ) : null}

      <div className="flex min-h-0 flex-1">
        <div
          ref={scroller}
          onScroll={onScroll}
          className="min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain"
        >
        <div className="mx-auto flex max-w-[780px] flex-col gap-4 px-4 pb-6 pt-5 sm:px-6">
          {hidden > 0 ? (
            <button
              onClick={() => setVisibleCount((count) => count + 400)}
              className="obs-press mx-auto inline-flex items-center gap-1.5 rounded-full border border-ink-700 bg-ink-850 px-2.5 py-1 text-[11px] text-slate-400 transition hover:border-sky-500/40 hover:bg-ink-800/60 hover:text-sky-200"
            >
              <ArrowDown size={11} className="rotate-180" />
              Afficher {Math.min(400, hidden)} événement{hidden > 1 ? "s" : ""} de
              plus
            </button>
          ) : null}

          {loading ? (
            <div className="space-y-4">
              {[0, 1, 2].map((index) => (
                <div key={index} className="space-y-2">
                  <div className="obs-skeleton h-3 w-24 rounded bg-ink-800" />
                  <div className="obs-skeleton h-16 rounded bg-ink-850/60" />
                </div>
              ))}
            </div>
          ) : error ? (
            <EmptyState error onRetry={onRetry} filter={activeAgent} />
          ) : rows.length ? (
            rows.map(({ block, event, separator }) => (
              <Fragment key={event.id}>
                {separator ? <DayLine ts={event.ts} /> : null}
                <div
                  id={`obs-event-${event.id}`}
                  data-event-ids={blockEventIds(block).join(" ")}
                  className="scroll-mt-6"
                >
                  <BlockRow block={block} />
                </div>
              </Fragment>
            ))
          ) : (
            <EmptyState filter={activeAgent} />
          )}
        </div>
        </div>
        <StepRail
          steps={steps}
          live={live}
          activeKey={activeStep}
          onGo={goToStep}
        />
      </div>

      {!stick && displayed.length > 0 ? (
        <div className="flex shrink-0 justify-center border-t border-ink-800/70 bg-ink-900/85 py-1.5 backdrop-blur-sm">
          <button
            onClick={() => {
              setStick(true);
              const element = scroller.current;
              if (element) element.scrollTop = element.scrollHeight;
            }}
            className="obs-press inline-flex items-center gap-1.5 rounded-full border border-sky-500/30 bg-ink-850 px-3 py-1.5 text-[11px] font-medium text-sky-300 transition hover:bg-ink-800 hover:shadow-sm"
          >
            <ArrowDown size={11} />
            Revenir en bas
          </button>
        </div>
      ) : null}
    </section>
  );
}
