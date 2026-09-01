import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useState } from "react"
import { toast } from "sonner"
import {
  ChevronRight,
  CircleAlert,
  Eraser,
  FileOutput,
  FoldVertical,
  ListPlus,
  Replace,
  Scissors,
  ShieldCheck,
  Stamp,
} from "lucide-react"
import {
  api,
  fmtTokens,
  shortId,
  type Doc,
  type ItemRow,
  type Report,
} from "@/lib/api"
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { ScrollArea } from "@/components/ui/scroll-area"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Textarea } from "@/components/ui/textarea"
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group"
import { cn } from "@/lib/utils"
import IndexView from "@/components/IndexView"

const CHANGED = "row-changed"

function parseRanges(spec: string): number[] {
  const out: number[] = []
  for (const part of spec.split(",")) {
    const p = part.trim()
    if (!p) continue
    if (p.includes("-")) {
      const [a, b] = p.split("-").map((x) => parseInt(x.trim(), 10))
      if (!isNaN(a) && !isNaN(b)) for (let i = a; i <= b; i++) out.push(i)
    } else {
      const n = parseInt(p, 10)
      if (!isNaN(n)) out.push(n)
    }
  }
  return out
}

function TypeChip({ it }: { it: ItemRow }) {
  if (it.is_call)
    return (
      <Badge variant="secondary" className="max-w-44 gap-1 px-1.5 font-normal">
        <span className="truncate font-mono text-xs">{it.name || "call"}</span>
      </Badge>
    )
  if (it.is_call_output)
    return (
      <Badge variant="outline" className="px-1.5 font-normal">
        output
      </Badge>
    )
  if (it.type === "reasoning")
    return (
      <Badge variant="outline" className="px-1.5 font-normal text-muted-foreground">
        thinking
      </Badge>
    )
  const role = it.role || it.type
  const variant = role === "user" ? "default" : role === "assistant" ? "secondary" : "outline"
  return (
    <Badge variant={variant} className="px-1.5 font-normal">
      {role}
    </Badge>
  )
}

export default function DocView({
  doc,
  scope,
  onScopeChange,
  selection,
  onSelectionChange,
}: {
  doc: Doc
  scope: string
  onScopeChange: (s: string) => void
  selection: Set<number>
  onSelectionChange: (s: Set<number>) => void
}) {
  const qc = useQueryClient()
  const [expanded, setExpanded] = useState<number | null>(null)
  const [rangeSpec, setRangeSpec] = useState("")
  const [result, setResult] = useState<string | null>(null)
  const [confirmOp, setConfirmOp] = useState<string | null>(null)
  const [validateOpen, setValidateOpen] = useState(false)
  const [publishOpen, setPublishOpen] = useState(false)
  const [view, setView] = useState<"table" | "index">("table")

  const fork = doc.fork
  const isDraft = fork != null && fork.status === "draft"

  const editMut = useMutation({
    mutationFn: (body: Parameters<typeof api.edit>[0]) => api.edit(body),
    onSuccess: (r: Report) => {
      qc.invalidateQueries({ queryKey: ["doc"] })
      qc.invalidateQueries({ queryKey: ["state"] })
      onSelectionChange(new Set())
      setResult(r.report)
    },
    onError: (e) => toast.error(e.message),
  })

  const publishMut = useMutation({
    mutationFn: () => api.publish(fork!.id),
    onSuccess: (r) => {
      qc.invalidateQueries({ queryKey: ["doc"] })
      qc.invalidateQueries({ queryKey: ["state"] })
      setPublishOpen(false)
      toast.success(`published ${shortId(r.id)}`, {
        description: `resume with: codex resume ${r.id}`,
        duration: 15000,
      })
    },
    onError: (e) => {
      setPublishOpen(false)
      toast.error(e.message)
    },
  })

  function toggle(no: number) {
    const next = new Set(selection)
    if (next.has(no)) next.delete(no)
    else next.add(no)
    onSelectionChange(next)
  }

  function addRanges() {
    const next = new Set(selection)
    for (const n of parseRanges(rangeSpec)) next.add(n)
    onSelectionChange(next)
    setRangeSpec("")
  }

  function runEdit(op: string, params: Record<string, unknown> = {}) {
    if (selection.size === 0 && op !== "inject" && op !== "uncompact") {
      toast.error("select items first")
      return
    }
    editMut.mutate({
      fork: fork!.id,
      op,
      scope,
      params,
      selection: { items: [...selection].sort((a, b) => a - b).join(",") },
    })
    setConfirmOp(null)
  }

  const maxTok = Math.max(1, ...doc.items.map((i) => i.tokens))
  const changedSet = new Set(fork?.changed_items ?? [])

  return (
    <div className="flex h-full min-w-0 flex-col">
      <header className="flex flex-col gap-2 px-4 py-3">
        <div className="flex items-center gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              {fork ? (
                <Scissors className="text-primary" data-icon="inline-start" />
              ) : (
                <ShieldCheck className="text-muted-foreground" data-icon="inline-start" />
              )}
              <span className="truncate font-semibold">
                {doc.title || (fork ? fork.name : shortId(doc.session_id))}
              </span>
              {fork && (
                <Badge variant={fork.status === "published" ? "secondary" : "default"}>
                  {fork.status}
                </Badge>
              )}
              {!fork && <Badge variant="outline">canonical — read-only</Badge>}
            </div>
            <div className="text-muted-foreground truncate text-xs">
              {doc.file} · {doc.cwd} · {doc.compacted} compaction(s)
            </div>
          </div>
          <span className="grow" />
          <div className="text-right">
            <div className="font-mono text-sm">{fmtTokens(doc.total_tokens)} tok</div>
            {doc.window && (
              <div
                className={cn(
                  "text-xs",
                  doc.window.pct >= 90 ? "text-destructive" : "text-muted-foreground",
                )}
              >
                {doc.window.pct}% of {Math.round(doc.window.limit / 1000)}k
              </div>
            )}
          </div>
        </div>

        {fork && <ForkBanner doc={doc} />}

        <div className="flex items-center gap-2">
          <ToggleGroup
            value={[scope]}
            onValueChange={(v) => v[0] && onScopeChange(v[0])}
            size="sm"
            variant="outline"
          >
            {["auto", "post-compact", "full"].map((s) => (
              <ToggleGroupItem key={s} value={s}>
                {s}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
          <Separator orientation="vertical" className="h-6" />
          <ToggleGroup
            value={[view]}
            onValueChange={(v) => v[0] && setView(v[0] as "table" | "index")}
            size="sm"
            variant="outline"
          >
            <ToggleGroupItem value="table">table</ToggleGroupItem>
            <ToggleGroupItem value="index">index</ToggleGroupItem>
          </ToggleGroup>
          <Separator orientation="vertical" className="h-6" />
          <Input
            className="h-8 w-36 font-mono text-xs"
            placeholder="ranges: 3-7,12"
            value={rangeSpec}
            onChange={(e) => setRangeSpec(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && addRanges()}
          />
          <Button variant="outline" size="sm" onClick={addRanges}>
            Add
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={selection.size === 0}
            onClick={() => onSelectionChange(new Set())}
          >
            <Eraser data-icon="inline-start" />
            Clear
          </Button>
          <Badge variant="secondary">{selection.size} selected</Badge>
          <span className="grow" />
          <Button variant="outline" size="sm" onClick={() => setValidateOpen(true)}>
            <CircleAlert data-icon="inline-start" />
            Validate
          </Button>
          {isDraft && (
            <Button size="sm" onClick={() => setPublishOpen(true)}>
              <Stamp data-icon="inline-start" />
              Publish
            </Button>
          )}
          {fork?.status === "published" && fork.published_path && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => publishMut.mutate()}
              disabled={publishMut.isPending}
              title="re-publish (overwrites the published copy)"
            >
              {publishMut.isPending ? <Spinner data-icon="inline-start" /> : <Stamp data-icon="inline-start" />}
              Re-publish
            </Button>
          )}
        </div>

        {view === "table" && isDraft && <EditBar onRun={runEdit} busy={editMut.isPending} />}
      </header>
      <Separator />

      {view === "index" ? (
        <IndexView
          ref_={doc.ref}
          editable={isDraft}
          selection={selection}
          onSelectionChange={onSelectionChange}
          onReplace={() => runEdit("replace", { style: "index" })}
          onDrop={() => setConfirmOp("drop")}
          busy={editMut.isPending}
        />
      ) : (
        <ScrollArea className="min-h-0 grow">
        <Table>
          <TableHeader className="sticky top-0 bg-background z-10">
            <TableRow>
              <TableHead className="w-10"></TableHead>
              <TableHead className="w-14">#</TableHead>
              <TableHead className="w-12">turn</TableHead>
              <TableHead className="w-40">type</TableHead>
              <TableHead className="w-24 text-right">tokens</TableHead>
              <TableHead>preview</TableHead>
              <TableHead className="w-8"></TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {doc.items.map((it) => (
              <ItemRows
                key={it.no}
                it={it}
                changed={changedSet.has(it.no)}
                changedClass={CHANGED}
                maxTok={maxTok}
                selected={selection.has(it.no)}
                onToggle={() => toggle(it.no)}
                expanded={expanded === it.no}
                onExpand={() => setExpanded(expanded === it.no ? null : it.no)}
                ref_={doc.ref}
              />
            ))}
          </TableBody>
        </Table>
      </ScrollArea>
      )}

      <ResultDialog result={result} onClose={() => setResult(null)} />
      <ValidateDialog open={validateOpen} onOpenChange={setValidateOpen} doc={doc} />
      <AlertDialog open={confirmOp === "drop"} onOpenChange={(v) => !v && setConfirmOp(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Drop {selection.size} item(s)?</AlertDialogTitle>
            <AlertDialogDescription>
              Paired tool call/output items are auto-included to keep the session resumable.
              The pre-edit backup (.cxcm-bak) is written automatically.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => runEdit("drop")}>
              Drop
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      <AlertDialog open={publishOpen} onOpenChange={setPublishOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Publish fork?</AlertDialogTitle>
            <AlertDialogDescription>
              Runs offline validation, then copies the fork into the canonical sessions tree.
              You resume it with <span className="font-mono">codex resume &lt;id&gt;</span>.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={() => publishMut.mutate()} disabled={publishMut.isPending}>
              Publish
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}

function ForkBanner({ doc }: { doc: Doc }) {
  const fork = doc.fork!
  return (
    <Collapsible className="rounded-md border bg-muted/40 px-3 py-2">
      <div className="flex items-center gap-2">
        <span className="text-sm">
          fork of <span className="font-mono text-xs">{shortId(fork.source_id)}</span> · channel{" "}
          <span className="font-mono text-xs">{fork.channel.length > 24 ? fork.channel.slice(0, 24) + "…" : fork.channel}</span>
          {fork.parent_fork && (
            <>
              {" "}
              · fork-of-fork via <span className="font-mono text-xs">{shortId(fork.parent_fork)}</span>
            </>
          )}
        </span>
        {fork.changed_items && fork.changed_items.length > 0 && (
          <Badge variant="outline" className={cn("px-1.5 font-normal", CHANGED)}>
            {fork.changed_items.length} changed vs source
          </Badge>
        )}
        <span className="grow" />
        <CollapsibleTrigger className="flex items-center gap-1 text-muted-foreground text-xs hover:text-foreground">
          ops history
          <ChevronRight className="transition-transform" data-icon="inline-end" />
        </CollapsibleTrigger>
      </div>
      <CollapsibleContent>
        <div className="mt-2 flex flex-col gap-1 border-t pt-2">
          {fork.chain.length > 0 && (
            <div className="text-muted-foreground font-mono text-xs">
              lineage: {fork.chain.map(shortId).join(" → ")} → {shortId(fork.id)}
            </div>
          )}
          {fork.ops.length === 0 ? (
            <p className="text-muted-foreground text-xs">no edits yet — this draft matches the source</p>
          ) : (
            fork.ops.map((op, i) => (
              <div key={i} className="flex items-center gap-2 text-xs">
                <Badge variant="secondary" className="px-1.5 font-mono">
                  {op.op}
                </Badge>
                <span className="font-mono text-muted-foreground">{op.items}</span>
                <span className="text-muted-foreground">
                  {op.tokens_before != null &&
                    `${fmtTokens(op.tokens_before)} → ${fmtTokens(op.tokens_after ?? 0)} tok`}
                </span>
                <span className="grow" />
                <span className="text-muted-foreground">{(op.at || "").slice(0, 19).replace("T", " ")}</span>
              </div>
            ))
          )}
        </div>
      </CollapsibleContent>
    </Collapsible>
  )
}

function EditBar({
  onRun,
  busy,
}: {
  onRun: (op: string, params?: Record<string, unknown>) => void
  busy: boolean
}) {
  const [keepChars, setKeepChars] = useState("400")
  const [minTokens, setMinTokens] = useState("")
  const [style, setStyle] = useState("index")
  const [summaryText, setSummaryText] = useState("")
  const [injectText, setInjectText] = useState("")
  const [injectRole, setInjectRole] = useState("user")
  const [injectLabel, setInjectLabel] = useState("injected_context")
  const [evictOut, setEvictOut] = useState("evicted-span.md")
  const [withSummary, setWithSummary] = useState(true)

  return (
    <div className="flex flex-wrap items-center gap-2 rounded-md border bg-muted/30 px-3 py-2">
      <span className="text-muted-foreground text-xs font-medium">edit draft:</span>
      <Button variant="destructive" size="sm" onClick={() => onRun("drop")}>
        <Eraser data-icon="inline-start" />
        Drop
      </Button>
      <Button
        variant="outline"
        size="sm"
        onClick={() =>
          onRun("trim-outputs", {
            keep_chars: parseInt(keepChars, 10) || 400,
            min_tokens: parseInt(minTokens, 10) || 0,
          })
        }
      >
        <Scissors data-icon="inline-start" />
        Trim outputs
      </Button>
      <Button
        variant="outline"
        size="sm"
        onClick={() =>
          onRun("trim-inputs", {
            keep_chars: parseInt(keepChars, 10) || 400,
            min_tokens: parseInt(minTokens, 10) || 0,
          })
        }
      >
        <Scissors data-icon="inline-start" />
        Trim inputs
      </Button>
      <Separator orientation="vertical" className="h-6" />
      <div className="flex items-center gap-1">
        <Label className="text-muted-foreground text-xs">keep-chars</Label>
        <Input
          className="h-8 w-16 font-mono text-xs"
          value={keepChars}
          onChange={(e) => setKeepChars(e.target.value)}
        />
        <Label className="text-muted-foreground text-xs">min-tokens</Label>
        <Input
          className="h-8 w-16 font-mono text-xs"
          placeholder="any"
          value={minTokens}
          onChange={(e) => setMinTokens(e.target.value)}
        />
      </div>
      <Separator orientation="vertical" className="h-6" />
      <Select value={style} onValueChange={(v) => v && setStyle(v)}>
        <SelectTrigger className="h-8 w-32 text-xs">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {["index", "chronicle", "short", "key-points"].map((s) => (
            <SelectItem key={s} value={s}>
              {s}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      <Button
        variant="outline"
        size="sm"
        onClick={() => {
          if (summaryText.trim()) onRun("replace", { summary_text: summaryText, style })
          else onRun("replace", { style })
        }}
        title={summaryText.trim() ? "splice your hand-written summary" : "summarize selection via LLM"}
      >
        <Replace data-icon="inline-start" />
        {summaryText.trim() ? "Replace w/ text" : "Replace w/ summary"}
      </Button>
      <Button variant="outline" size="sm" onClick={() => onRun("uncompact", { which: "last" })}>
        <FoldVertical data-icon="inline-start" />
        Uncompact
      </Button>
      <Button
        variant="outline"
        size="sm"
        onClick={() =>
          onRun("evict", {
            out: evictOut,
            with_summary: withSummary,
            style: "key-points",
          })
        }
      >
        <FileOutput data-icon="inline-start" />
        Evict
      </Button>
      <Input
        className="h-8 w-40 font-mono text-xs"
        value={evictOut}
        onChange={(e) => setEvictOut(e.target.value)}
        title="eviction archive path"
      />
      <label className="flex items-center gap-1 text-muted-foreground text-xs">
        <input type="checkbox" checked={withSummary} onChange={(e) => setWithSummary(e.target.checked)} />
        +summary
      </label>
      <Separator orientation="vertical" className="h-6" />
      <Textarea
        className="h-8 min-h-8 w-52 font-mono text-xs"
        placeholder="custom summary text (optional — empty = LLM)"
        value={summaryText}
        onChange={(e) => setSummaryText(e.target.value)}
      />
      <div className="flex w-full items-center gap-2">
        <Textarea
          className="min-h-8 font-mono text-xs"
          placeholder="inject: text to append as a new turn (wrapped in <label> tags)"
          value={injectText}
          onChange={(e) => setInjectText(e.target.value)}
        />
      </div>
      <div className="flex items-center gap-2">
        <Select value={injectRole} onValueChange={(v) => v && setInjectRole(v)}>
          <SelectTrigger className="h-8 w-28 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {["user", "developer", "assistant"].map((r) => (
              <SelectItem key={r} value={r}>
                {r}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <Input
          className="h-8 w-36 font-mono text-xs"
          value={injectLabel}
          onChange={(e) => setInjectLabel(e.target.value)}
          title="wrapper tag name"
        />
        <Button
          variant="outline"
          size="sm"
          disabled={!injectText.trim()}
          onClick={() => {
            onRun("inject", { text: injectText, role: injectRole, label: injectLabel })
            setInjectText("")
          }}
        >
          <ListPlus data-icon="inline-start" />
          Inject
        </Button>
        {busy && <Spinner />}
      </div>
    </div>
  )
}

function ItemRows({
  it,
  changed,
  changedClass,
  maxTok,
  selected,
  onToggle,
  expanded,
  onExpand,
  ref_,
}: {
  it: ItemRow
  changed: boolean
  changedClass: string
  maxTok: number
  selected: boolean
  onToggle: () => void
  expanded: boolean
  onExpand: () => void
  ref_: string
}) {
  const contentQuery = useQuery({
    queryKey: ["content", ref_, it.no],
    queryFn: () => api.content(ref_, String(it.no)),
    enabled: expanded,
  })
  return (
    <>
      <TableRow
        className={cn("cursor-pointer", selected && "bg-accent", changed && changedClass)}
        onClick={onExpand}
      >
        <TableCell onClick={(e) => e.stopPropagation()}>
          <input
            type="checkbox"
            className="accent-primary"
            checked={selected}
            onChange={onToggle}
          />
        </TableCell>
        <TableCell className="font-mono text-xs text-muted-foreground">{it.no}</TableCell>
        <TableCell className="font-mono text-xs text-muted-foreground">{it.turn}</TableCell>
        <TableCell>
          <TypeChip it={it} />
        </TableCell>
        <TableCell className="text-right">
          <div className="font-mono text-xs">{fmtTokens(it.tokens)}</div>
          <div className="bg-muted h-1 rounded">
            <div
              className="bg-primary/60 h-1 rounded"
              style={{ width: `${Math.max(2, (it.tokens / maxTok) * 100)}%` }}
            />
          </div>
        </TableCell>
        <TableCell className="max-w-0">
          <div className="truncate text-sm">{it.preview || <span className="text-muted-foreground">(empty)</span>}</div>
        </TableCell>
        <TableCell>
          <ChevronRight
            className={cn("text-muted-foreground transition-transform", expanded && "rotate-90")}
            data-icon="inline-end"
          />
        </TableCell>
      </TableRow>
      {expanded && (
        <TableRow>
          <TableCell colSpan={7} className="bg-muted/30 p-0">
            <div className="p-3">
              {contentQuery.isLoading ? (
                <Spinner />
              ) : (
                <pre className="max-h-96 overflow-auto font-mono text-xs whitespace-pre-wrap">
                  {contentQuery.data?.items[0]?.text ?? "(no content)"}
                </pre>
              )}
            </div>
          </TableCell>
        </TableRow>
      )}
    </>
  )
}

function ResultDialog({ result, onClose }: { result: string | null; onClose: () => void }) {
  return (
    <Dialog open={result != null} onOpenChange={(v) => !v && onClose()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Operation applied</DialogTitle>
          <DialogDescription>Saved atomically with a .cxcm-bak backup; validated after write.</DialogDescription>
        </DialogHeader>
        <pre className="max-h-72 overflow-auto rounded-md bg-muted p-3 font-mono text-xs whitespace-pre-wrap">
          {result}
        </pre>
      </DialogContent>
    </Dialog>
  )
}

function ValidateDialog({
  open,
  onOpenChange,
  doc,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  doc: Doc
}) {
  const q = useQuery({
    queryKey: ["validate", doc.ref],
    queryFn: () => api.validate(doc.ref),
    enabled: open,
  })
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Validation — {shortId(doc.session_id)}</DialogTitle>
          <DialogDescription>Offline structural check (pairs, reasoning, meta).</DialogDescription>
        </DialogHeader>
        {q.isLoading ? (
          <Spinner />
        ) : (q.data?.issues.length ?? 0) === 0 ? (
          <Alert>
            <ShieldCheck data-icon="inline-start" />
            <AlertTitle>OK</AlertTitle>
            <AlertDescription>No issues found.</AlertDescription>
          </Alert>
        ) : (
          <div className="flex max-h-72 flex-col gap-1 overflow-auto">
            {q.data!.issues.map((i, idx) => (
              <div key={idx} className="flex gap-2 text-sm">
                <Badge variant={i.severity === "error" ? "destructive" : "outline"}>{i.severity}</Badge>
                <span>{i.message}</span>
              </div>
            ))}
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
