import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { useEffect, useState } from "react"
import { toast } from "sonner"
import { Bot, GitBranch, Plus, RefreshCw, Scissors } from "lucide-react"
import { api, fmtSize, fmtTime, shortId, type State } from "@/lib/api"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { ScrollArea } from "@/components/ui/scroll-area"
import { Separator } from "@/components/ui/separator"
import { Spinner } from "@/components/ui/spinner"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { cn } from "@/lib/utils"
import AgentPanel from "@/components/AgentPanel"
import DocView from "@/components/DocView"

export default function App() {
  const [ref, setRef] = useState<string | null>(null)
  const [scope, setScope] = useState<string>("auto")
  const [selection, setSelection] = useState<Set<number>>(new Set())
  const [forkDialogOpen, setForkDialogOpen] = useState(false)
  const [agentOpen, setAgentOpen] = useState(false)

  const stateQuery = useQuery({ queryKey: ["state"], queryFn: api.state })
  const docQuery = useQuery({
    queryKey: ["doc", ref, scope],
    queryFn: () => api.doc(ref!, scope),
    enabled: ref !== null,
  })

  function selectDoc(id: string) {
    setRef(id)
    setSelection(new Set())
  }

  return (
    <div className="flex h-screen bg-background text-foreground">
      <aside className="flex w-80 shrink-0 flex-col border-r">
        <header className="flex items-center gap-2 px-4 py-3">
          <Scissors className="text-primary" data-icon="inline-start" />
          <div className="font-semibold">cissor</div>
          <span className="text-muted-foreground text-xs">codex context editor</span>
          <span className="grow" />
          <Button
            variant={agentOpen ? "secondary" : "ghost"}
            size="icon"
            title="cissor agent"
            onClick={() => setAgentOpen((v) => !v)}
          >
            <Bot data-icon="inline-start" />
          </Button>
          <Button
            variant="ghost"
            size="icon"
            title="refresh"
            onClick={() => stateQuery.refetch()}
          >
            {stateQuery.isFetching ? <Spinner /> : <RefreshCw data-icon="inline-start" />}
          </Button>
        </header>
        <Separator />
        <div className="min-h-0 grow">
          {stateQuery.isLoading ? (
            <div className="flex justify-center p-8">
              <Spinner />
            </div>
          ) : (
            <StateTabs
              state={stateQuery.data!}
              activeRef={ref}
              onSelect={selectDoc}
              onForkNew={() => setForkDialogOpen(true)}
            />
          )}
        </div>
      </aside>
      <main className="min-w-0 grow overflow-hidden">
        {ref === null ? (
          <Empty className="h-full">
            <EmptyHeader>
              <EmptyTitle>No session selected</EmptyTitle>
              <EmptyDescription>
                Pick a session or fork from the sidebar. Canonical sessions are read-only;
                editing happens on fork drafts.
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : docQuery.isLoading || !docQuery.data ? (
          <div className="flex h-full items-center justify-center">
            <Spinner className="size-8" />
          </div>
        ) : (
          <DocView
            doc={docQuery.data}
            scope={scope}
            onScopeChange={setScope}
            selection={selection}
            onSelectionChange={setSelection}
          />
        )}
      </main>
      {stateQuery.data && (
        <ForkDialog
          open={forkDialogOpen}
          onOpenChange={setForkDialogOpen}
          state={stateQuery.data}
          defaultRef={ref ?? ""}
          onForked={(id) => {
            setForkDialogOpen(false)
            selectDoc(id)
          }}
        />
      )}
      <AgentPanel
        open={agentOpen}
        onOpenChange={setAgentOpen}
        docRef={ref}
        docTitle={docQuery.data?.title}
      />
    </div>
  )
}

function StateTabs({
  state,
  activeRef,
  onSelect,
}: {
  state: State
  activeRef: string | null
  onSelect: (id: string) => void
  onForkNew: () => void
}) {
  const byChannel = new Map<string, typeof state.forks>()
  for (const f of state.forks) {
    const list = byChannel.get(f.channel) ?? []
    list.push(f)
    byChannel.set(f.channel, list)
  }
  const forkIds = new Set(state.forks.map((f) => f.id))
  return (
    <Tabs defaultValue="sessions" className="flex h-full flex-col gap-0">
      <div className="px-3 pt-2">
        <TabsList className="w-full">
          <TabsTrigger value="sessions" className="grow">
            Sessions
          </TabsTrigger>
          <TabsTrigger value="forks" className="grow">
            Forks
            <Badge variant="secondary">{state.forks.length}</Badge>
          </TabsTrigger>
        </TabsList>
      </div>
      <TabsContent value="sessions" className="min-h-0 grow">
        <ScrollArea className="h-full">
          <div className="flex flex-col gap-0.5 p-2">
            {state.sessions.length === 0 && (
              <p className="text-muted-foreground p-4 text-sm">no codex sessions found</p>
            )}
            {state.sessions.map((s) => {
              const isFork = forkIds.has(s.id)
              return (
                <button
                  key={s.id}
                  onClick={() => onSelect(s.id)}
                  className={cn(
                    "flex flex-col gap-0.5 rounded-md px-2 py-1.5 text-left hover:bg-accent",
                    activeRef === s.id && "bg-accent",
                  )}
                >
                  <div className="flex items-center gap-2">
                    <span className="truncate text-sm font-medium">
                      {s.title || s.name || shortId(s.id)}
                    </span>
                    {isFork && (
                      <Badge variant="outline" className="px-1 py-0">
                        <GitBranch data-icon="inline-start" />
                        fork
                      </Badge>
                    )}
                    <span className="grow" />
                    <span className="text-muted-foreground text-xs">
                      {fmtSize(s.size_bytes)}
                    </span>
                  </div>
                  <div className="text-muted-foreground truncate text-xs">
                    <span className="font-mono">{shortId(s.id)}</span> · {fmtTime(s.timestamp)}
                    {s.preview ? ` · ${s.preview}` : ""}
                  </div>
                </button>
              )
            })}
          </div>
        </ScrollArea>
      </TabsContent>
      <TabsContent value="forks" className="min-h-0 grow">
        <ScrollArea className="h-full">
          <div className="flex flex-col gap-3 p-3">
            {state.forks.length === 0 && (
              <p className="text-muted-foreground text-sm">no forks yet — fork a session to edit it</p>
            )}
            {[...byChannel.entries()].map(([channel, forks]) => (
              <div key={channel} className="flex flex-col gap-1">
                <div className="text-muted-foreground truncate font-mono text-xs">
                  channel: {channel.length > 20 ? channel.slice(0, 20) + "…" : channel}
                </div>
                {forks.map((f) => (
                  <button
                    key={f.id}
                    onClick={() => onSelect(f.id)}
                    className={cn(
                      "flex flex-col gap-0.5 rounded-md border px-2 py-1.5 text-left hover:bg-accent",
                      activeRef === f.id && "bg-accent",
                    )}
                  >
                    <div className="flex items-center gap-2">
                      <GitBranch className="text-muted-foreground" data-icon="inline-start" />
                      <span className="truncate text-sm">{f.name}</span>
                      <span className="grow" />
                      <Badge
                        variant={f.status === "published" ? "secondary" : "default"}
                        className="px-1 py-0"
                      >
                        {f.status}
                      </Badge>
                    </div>
                    <div className="text-muted-foreground text-xs">
                      {shortId(f.id)} · {f.ops.length} ops · forked {fmtTime(f.forked_at)}
                    </div>
                    {f.chain.length > 1 && (
                      <div className="text-muted-foreground truncate font-mono text-xs">
                        {f.chain.map(shortId).join(" → ")}
                      </div>
                    )}
                  </button>
                ))}
              </div>
            ))}
          </div>
        </ScrollArea>
      </TabsContent>
    </Tabs>
  )
}

function ForkDialog({
  open,
  onOpenChange,
  state,
  defaultRef,
  onForked,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  state: State
  defaultRef: string
  onForked: (id: string) => void
}) {
  const qc = useQueryClient()
  const [ref, setRef] = useState(defaultRef)
  const [name, setName] = useState("")
  const [channel, setChannel] = useState("")

  useEffect(() => {
    if (open) {
      setRef(defaultRef)
      setName("")
      setChannel("")
    }
  }, [open, defaultRef])

  const mut = useMutation({
    mutationFn: () =>
      api.fork({ ref, name: name || undefined, channel: channel || undefined }),
    onSuccess: (r) => {
      toast.success(`fork created: ${r.name} (${shortId(r.id)})`)
      if (r.warning) toast.warning(r.warning)
      qc.invalidateQueries({ queryKey: ["state"] })
      onForked(r.id)
    },
    onError: (e) => toast.error(e.message),
  })

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Fork a session</DialogTitle>
          <DialogDescription>
            Creates an editable draft copy. Canonical sessions are never modified.
          </DialogDescription>
        </DialogHeader>
        <div className="flex flex-col gap-4">
          <div className="flex flex-col gap-2">
            <Label htmlFor="fork-ref">Session ref (id/prefix/latest)</Label>
            <Input id="fork-ref" value={ref} onChange={(e) => setRef(e.target.value)} />
            <p className="text-muted-foreground truncate text-xs">
              newest: {state.sessions[0] ? shortId(state.sessions[0].id) : "—"}
            </p>
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor="fork-name">Name (optional)</Label>
            <Input
              id="fork-name"
              placeholder="auto: slug-of-first-request-fork"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div className="flex flex-col gap-2">
            <Label htmlFor="fork-channel">Channel (optional)</Label>
            <Input
              id="fork-channel"
              placeholder="default: source session id"
              value={channel}
              onChange={(e) => setChannel(e.target.value)}
            />
          </div>
        </div>
        <DialogFooter>
          <Button onClick={() => mut.mutate()} disabled={mut.isPending || !ref.trim()}>
            {mut.isPending && <Spinner data-icon="inline-start" />}
            <Plus data-icon="inline-start" />
            Fork
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
