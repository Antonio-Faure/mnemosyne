import { formatNumber } from "./format";
import type { ObsEvent } from "./types";

export interface Summary {
  title: string;
  detail: string | null;
}

function payloadSummary(payload: Record<string, unknown>): string {
  const bits: string[] = [];
  const source = payload.source_id;
  if (source) bits.push(`source ${source}`);
  if (payload.seed_index !== undefined) bits.push(`seed ${payload.seed_index}`);
  if (payload.interval_s) bits.push(`intervalle ${payload.interval_s}s`);
  if (payload.limit) bits.push(`limite ${payload.limit}`);
  return bits.join(" · ");
}

export function summarize(event: ObsEvent): Summary {
  const payload = event.payload ?? {};
  switch (event.kind) {
    case "session.created":
      return {
        title: "session ouverte",
        detail: `${payload.type ?? "—"} · départ ${payload.agent ?? "—"}`,
      };
    case "task.status":
      return {
        title: `statut ${payload.from ?? "?"} → ${payload.to ?? "?"}`,
        detail: payload.note || null,
      };
    case "activation.returned":
      return {
        title: "retour à l'orchestrateur",
        detail: `${payload.status ?? "?"} · retour ${payload.agent ?? "?"}`,
      };
    case "activation.start": {
      const bits = [`${payload.messages ?? 0} message(s)`];
      if (payload.turn_cap) bits.push(`cap ${payload.turn_cap} tours`);
      if (payload.objective) bits.push(String(payload.objective));
      return {
        title: `activation ${event.actor ?? "agent"}`,
        detail: bits.join(" · "),
      };
    }
    case "activation.end": {
      const bits = [`${payload.turns ?? "?"} tour(s)`];
      if (payload.duration_s !== undefined) bits.push(`${payload.duration_s}s`);
      if (payload.branch) bits.push(`branche ${payload.branch}`);
      if (payload.error) bits.push(`erreur : ${payload.error}`);
      if (payload.finish) bits.push(String(payload.finish));
      return {
        title: `fin d'activation ${event.actor ?? "agent"}`,
        detail: bits.join(" · "),
      };
    }
    case "mailbox.message":
      return {
        title: `${payload.from ?? "?"} → ${payload.to ?? "?"}`,
        detail: payload.body || payload.preview || null,
      };
    case "email.wait":
      return {
        title: `attente email #${payload.wait_id ?? "?"}`,
        detail:
          [
            payload.from ? `de ${payload.from}` : null,
            payload.subject_contains ? `sujet ${payload.subject_contains}` : null,
            payload.in_reply_to ? "fil de réponse" : null,
            payload.timeout_s ? `timeout ${payload.timeout_s}s` : null,
          ]
            .filter(Boolean)
            .join(" · ") || null,
      };
    case "email.received":
      return {
        title: "email reçu",
        detail:
          [payload.from, payload.subject].filter(Boolean).join(" · ") || null,
      };
    case "email.timeout":
      return {
        title: `attente email #${payload.wait_id ?? "?"} expirée`,
        detail: payload.timeout_s
          ? `aucun email après ${payload.timeout_s}s`
          : null,
      };
    case "llm.call": {
      const tools =
        Array.isArray(payload.tools) && payload.tools.length
          ? ` · outils : ${payload.tools.join(", ")}`
          : "";
      const tokens = `${formatNumber(payload.prompt_tokens)} prompt · ${formatNumber(
        payload.completion_tokens,
      )} sortie · ${formatNumber(payload.cached_tokens)} cache`;
      const context = payload.messages_count
        ? `${payload.messages_count} messages · `
        : "";
      return {
        title: `appel LLM ${payload.model ?? ""}`.trim(),
        detail: `${context}${tokens}${tools}${payload.text ? ` — ${payload.text}` : ""}`,
      };
    }
    case "tool.call":
      return {
        title: `outil ${payload.name ?? "?"}`,
        detail: payload.args || null,
      };
    case "tool.result":
      return {
        title: `résultat ${payload.name ?? "outil"}`,
        detail: payload.preview || null,
      };
    case "job.start": {
      const summary = payloadSummary(payload.payload ?? {});
      return {
        title: `job ${payload.kind ?? ""} démarré`.trim(),
        detail: summary || null,
      };
    }
    case "job.end": {
      const bits: string[] = [];
      if (payload.duration_s !== undefined) bits.push(`${payload.duration_s}s`);
      if (payload.activity) bits.push(String(payload.activity));
      if (payload.error) bits.push(`erreur : ${payload.error}`);
      const updates = payload.updates;
      if (updates && typeof updates === "object") {
        const keys = Object.keys(updates as Record<string, unknown>);
        if (keys.length) bits.push(`maj ${keys.join(", ")}`);
      }
      return {
        title: `job terminé (${payload.status ?? "done"})`.trim(),
        detail: bits.join(" · ") || null,
      };
    }
    default:
      return { title: event.kind, detail: null };
  }
}

/** Events the conversation never shows as steps: empty LLM turns and the
 *  redundant `finish` tool exchange. */
export function isRenderable(event: ObsEvent): boolean {
  if (event.kind === "llm.call" && !String(event.payload?.text ?? "").trim()) {
    return false;
  }
  if (
    (event.kind === "tool.call" || event.kind === "tool.result") &&
    String(event.payload?.name ?? "").toLowerCase() === "finish"
  ) {
    return false;
  }
  return true;
}
