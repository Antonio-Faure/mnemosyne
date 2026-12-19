export type SessionFamily = "task" | "job";

export interface Session {
  id: string;
  family: SessionFamily;
  type: string;
  title: string;
  agent: string | null;
  status: string;
  notable: boolean;
  started_at: string;
  ended_at: string | null;
  updated_at: string;
  meta: Record<string, unknown> | null;
  event_count: number;
}

export interface ObsEvent {
  id: number;
  session_id: string;
  ts: string;
  kind: string;
  actor: string | null;
  payload: Record<string, any> | null;
}

export interface ResolverResultReview {
  decision: string;
  notes: string | null;
  reviewed_at: string | null;
}

export interface ResolverResult {
  task_id: number;
  segment_id: string;
  sentence: string;
  context: string;
  image_context: string;
  status: string;
  status_label: string;
  asset_id: string | null;
  image_url: string | null;
  page_url: string | null;
  source_id: string | null;
  source_name: string | null;
  width: number | null;
  height: number | null;
  image_bytes: number | null;
  image_format: string | null;
  evidence: string;
  illustration_evidence: string;
  review: ResolverResultReview | null;
  has_image: boolean;
  validated: boolean;
  updated_at: string;
}

export interface ResultsResponse {
  results: ResolverResult[];
}
