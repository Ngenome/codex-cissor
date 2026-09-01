export type SessionRow = {
  id: string
  path: string
  timestamp: string
  cwd: string
  size_bytes: number
  name: string
  title: string
  preview: string
}

export type OpRow = {
  op: string
  at: string
  items?: string
  tokens_before?: number
  tokens_after?: number
}

export type ForkRow = {
  id: string
  name: string
  channel: string
  source_id: string
  parent_fork: string | null
  chain: string[]
  status: string
  forked_at: string
  ops: OpRow[]
  published_path: string | null
  changed_items?: number[]
}

export type ItemRow = {
  no: number
  turn: number
  type: string
  role: string | null
  name: string | null
  tokens: number
  preview: string
  is_call: boolean
  is_call_output: boolean
}

export type ContentRow = ItemRow & { text: string }

export type Doc = {
  ref: string
  session_id: string
  file: string
  cwd: string
  scope: string
  compacted: number
  items: ItemRow[]
  total_tokens: number
  real_usage: Record<string, unknown> | null
  window?: { limit: number; pct: number } | null
  fork: ForkRow | null
  title?: string
}

export type State = {
  sessions: SessionRow[]
  forks: ForkRow[]
  config: { model: string; encoding: string; context_window_tokens: number }
  styles: string[]
}

export type EditBody = {
  fork: string
  op: string
  scope?: string
  selection?: {
    turns?: string
    items?: string
    from_text?: string
    to_text?: string
    turn_from_text?: string
    turn_to_text?: string
    all?: boolean
  }
  params?: Record<string, unknown>
}

export type Report = { report: string; tokens_after: number }

export type IndexTurn = {
  turn: number
  title: string
  summary: string
  category: string
  tags: string[]
  items: number[]
  tokens: number
  categories: string[]
}

export type IndexData = {
  schema: number
  session_id: string
  model: string
  focus: string
  generated_at: string
  chunks: number
  source: { path: string; mtime: number; size: number }
  turns: IndexTurn[]
}

export type IndexState = {
  cached: boolean
  stale: boolean
  index: IndexData | null
  outline: { turns: Omit<IndexTurn, "title" | "summary" | "tags">[] }
}

async function handle(res: Response) {
  const j = await res.json()
  if (!res.ok) throw new Error(j.error || res.statusText)
  return j
}

async function post<T>(path: string, body: unknown): Promise<T> {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then(handle) as Promise<T>
}

export const api = {
  state: () => fetch("/api/state").then(handle) as Promise<State>,
  doc: (ref: string, scope: string) =>
    fetch(`/api/doc?ref=${encodeURIComponent(ref)}&scope=${scope}`).then(handle) as Promise<Doc>,
  content: (ref: string, items: string) =>
    fetch(`/api/content?ref=${encodeURIComponent(ref)}&items=${encodeURIComponent(items)}`).then(
      handle,
    ) as Promise<{ items: ContentRow[] }>,
  fork: (body: { ref: string; name?: string; channel?: string; suffix?: string }) =>
    post<{ id: string; name: string; channel: string; warning?: string }>("/api/fork", body),
  edit: (body: EditBody) => post<Report>("/api/edit", body),
  publish: (fork: string, republish?: boolean) =>
    post<{ id: string; path: string; fork_id: string; warnings: string[] }>("/api/publish", {
      fork,
      republish,
    }),
  validate: (ref: string) =>
    fetch(`/api/validate?ref=${encodeURIComponent(ref)}`).then(handle) as Promise<{
      session: string
      issues: { severity: string; message: string }[]
    }>,
  indexState: (ref: string) =>
    fetch(`/api/index?ref=${encodeURIComponent(ref)}`).then(handle) as Promise<IndexState>,
  indexGenerate: (ref: string, focus?: string) =>
    post<IndexData>("/api/index/generate", { ref, focus: focus || undefined }),
}

export function shortId(id: string) {
  return (id ?? "").slice(0, 8)
}

export function fmtTokens(n: number) {
  return n.toLocaleString("en-US")
}

export function fmtSize(bytes: number) {
  if (bytes > 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)}M`
  return `${Math.max(1, Math.round(bytes / 1024))}K`
}

export function fmtTime(ts: string) {
  return (ts || "").replace("T", " ").slice(0, 19)
}
