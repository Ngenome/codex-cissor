import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { toast } from "sonner"
import { Sparkles } from "lucide-react"
import { api, fmtTokens, type IndexState, type IndexTurn } from "@/lib/api"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { cn } from "@/lib/utils"

export const CATEGORY_CLASS: Record<string, string> = {
  user: "border-l-blue-500 bg-blue-500/5",
  assistant: "border-l-violet-500 bg-violet-500/5",
  read: "border-l-emerald-500 bg-emerald-500/5",
  write: "border-l-amber-500 bg-amber-500/5",
  meta: "border-l-zinc-500 bg-zinc-500/5",
  mixed: "border-l-sky-500 bg-sky-500/5",
}

export const CATEGORY_DOT: Record<string, string> = {
  user: "bg-blue-500",
  assistant: "bg-violet-500",
  read: "bg-emerald-500",
  write: "bg-amber-500",
  meta: "bg-zinc-500",
  mixed: "bg-sky-500",
}

export default function IndexView({
  ref_,
  editable,
  selection,
  onSelectionChange,
  onReplace,
  onDrop,
  busy,
}: {
  ref_: string
  editable: boolean
  selection: Set<number>
  onSelectionChange: (s: Set<number>) => void
  onReplace: () => void
  onDrop: () => void
  busy: boolean
}) {
  const qc = useQueryClient()
  const [focus, setFocus] = useState("")
  const stateQuery = useQuery({
    queryKey: ["index", ref_],
    queryFn: () => api.indexState(ref_),
  })

  const genMut = useMutation({
    mutationFn: () => api.indexGenerate(ref_, focus.trim() || undefined),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["index"] })
      toast.success("index generated")
    },
    onError: (e) => toast.error(e.message),
  })

  if (stateQuery.isLoading) {
    return (
      <div className="flex h-full items-center justify-center">
        <Spinner className="size-8" />
      </div>
    )
  }
  const state = stateQuery.data as IndexState | undefined
  if (!state) return null

  const index = state.index
  const turns: IndexTurn[] = index?.turns ?? state.outline.turns.map((t) => ({ ...t, title: "", summary: "", tags: [] }))

  function toggleTurn(items: number[]) {
    const allSelected = items.every((n) => selection.has(n))
    const next = new Set(selection)
    for (const n of items) {
      if (allSelected) next.delete(n)
      else next.add(n)
    }
    onSelectionChange(next)
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 px-4 py-2">
        {index ? (
          <>
            <Badge variant={state.stale ? "destructive" : "secondary"}>
              {state.stale ? "stale — session changed" : "cached"}
            </Badge>
            <span className="text-muted-foreground text-xs">
              {index.model} · {index.generated_at.replace("T", " ").slice(0, 19)}
              {index.chunks > 1 ? ` · ${index.chunks} chunks` : ""}
            </span>
          </>
        ) : (
          <span className="text-muted-foreground text-xs">
            no index yet — generate one to map what each turn holds
          </span>
        )}
        <span className="grow" />
        <Input
          className="h-8 w-56 text-xs"
          placeholder="focus (optional): what are you hunting for?"
          value={focus}
          onChange={(e) => setFocus(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && genMut.mutate()}
        />
        <Button size="sm" onClick={() => genMut.mutate()} disabled={genMut.isPending}>
          {genMut.isPending ? (
            <Spinner data-icon="inline-start" />
          ) : (
            <Sparkles data-icon="inline-start" />
          )}
          {index ? "Regenerate" : "Generate index"}
        </Button>
      </div>

      {editable && selection.size > 0 && (
        <div className="flex items-center gap-2 border-t bg-muted/30 px-4 py-2">
          <Badge variant="secondary">{selection.size} items selected</Badge>
          <span className="grow" />
          <Button variant="outline" size="sm" disabled={busy} onClick={onDrop}>
            Drop
          </Button>
          <Button variant="outline" size="sm" disabled={busy} onClick={onReplace}>
            Replace w/ summary
          </Button>
        </div>
      )}
      {!editable && selection.size > 0 && (
        <div className="border-t bg-muted/30 px-4 py-2 text-muted-foreground text-xs">
          selection is view-only — fork this session to edit it
        </div>
      )}

      {genMut.isPending && (
        <div className="flex items-center gap-2 px-4 py-2 text-muted-foreground text-xs">
          <Spinner /> indexing the whole conversation with {stateQuery.data?.index ? "…" : "the model — this can take a minute for large sessions"}
        </div>
      )}

      <div className="min-h-0 grow overflow-y-auto px-4 py-2">
        <div className="mb-2 flex flex-wrap gap-3 text-muted-foreground text-xs">
          {Object.entries(CATEGORY_DOT).map(([cat, dot]) => (
            <span key={cat} className="flex items-center gap-1">
              <span className={cn("size-2 rounded-full", dot)} /> {cat}
            </span>
          ))}
        </div>
        <div className="flex flex-col gap-2">
          {turns.map((t) => {
            const allSel = t.items.length > 0 && t.items.every((n) => selection.has(n))
            const someSel = t.items.some((n) => selection.has(n))
            return (
              <button
                key={t.turn}
                onClick={() => toggleTurn(t.items)}
                className={cn(
                  "flex flex-col gap-1 rounded-md border border-l-4 px-3 py-2 text-left hover:bg-accent/50",
                  CATEGORY_CLASS[t.category] || "border-l-muted",
                  allSel && "ring-primary ring-2",
                  someSel && !allSel && "ring-primary/40 ring-2",
                )}
              >
                <div className="flex items-center gap-2">
                  <span className="font-mono text-muted-foreground text-xs">t{t.turn}</span>
                  <span className="truncate text-sm font-medium">
                    {t.title || <span className="text-muted-foreground">(unlabeled — generate index)</span>}
                  </span>
                  <Badge variant="outline" className="px-1.5 font-normal">
                    {t.category}
                  </Badge>
                  {(t.tags || []).slice(0, 3).map((tag) => (
                    <Badge key={tag} variant="secondary" className="px-1.5 font-normal">
                      {tag}
                    </Badge>
                  ))}
                  <span className="grow" />
                  <span className="text-muted-foreground font-mono text-xs">
                    {t.items.length} items · {fmtTokens(t.tokens)} tok
                  </span>
                </div>
                {t.summary && <p className="text-muted-foreground line-clamp-2 text-xs">{t.summary}</p>}
              </button>
            )
          })}
        </div>
      </div>
    </div>
  )
}
