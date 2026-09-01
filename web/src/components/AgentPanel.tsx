import { useChat } from "@ai-sdk/react"
import { useQueryClient } from "@tanstack/react-query"
import {
  DefaultChatTransport,
  isDynamicToolUIPart,
  isToolUIPart,
  type DynamicToolUIPart,
  type ToolUIPart,
  type UIMessage,
} from "ai"
import { Bot, Eraser, X } from "lucide-react"
import { useEffect, useMemo, useRef, useState } from "react"
import { toast } from "sonner"
import { shortId } from "@/lib/api"
import { cn } from "@/lib/utils"
import {
  Conversation,
  ConversationContent,
  ConversationEmptyState,
  ConversationScrollButton,
} from "@/components/ai-elements/conversation"
import { Message, MessageContent, MessageResponse } from "@/components/ai-elements/message"
import {
  PromptInput,
  PromptInputBody,
  PromptInputFooter,
  PromptInputSubmit,
  PromptInputTextarea,
} from "@/components/ai-elements/prompt-input"
import {
  Reasoning,
  ReasoningContent,
  ReasoningTrigger,
} from "@/components/ai-elements/reasoning"
import { Tool, ToolContent, ToolHeader, ToolInput, ToolOutput } from "@/components/ai-elements/tool"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"

const transport = new DefaultChatTransport({ api: "/api/chat" })

type ToolPart = ToolUIPart | DynamicToolUIPart

function isToolPart(part: UIMessage["parts"][number]): part is ToolPart {
  return isToolUIPart(part) || isDynamicToolUIPart(part)
}

function ToolPartView({ part }: { part: ToolPart }) {
  return (
    <Tool>
      {isDynamicToolUIPart(part) ? (
        <ToolHeader type="dynamic-tool" state={part.state} toolName={part.toolName} />
      ) : (
        <ToolHeader type={part.type} state={part.state} />
      )}
      <ToolContent>
        {part.input != null && <ToolInput input={part.input} />}
        <ToolOutput output={part.output} errorText={part.errorText} />
      </ToolContent>
    </Tool>
  )
}

function AssistantParts({ message }: { message: UIMessage }) {
  return (
    <>
      {message.parts.map((part, i) => {
        if (part.type === "text") {
          return <MessageResponse key={i}>{part.text}</MessageResponse>
        }
        if (part.type === "reasoning" && part.text) {
          return (
            <Reasoning key={i} isStreaming={part.state === "streaming"}>
              <ReasoningTrigger />
              <ReasoningContent>{part.text}</ReasoningContent>
            </Reasoning>
          )
        }
        if (isToolPart(part)) {
          return <ToolPartView key={i} part={part} />
        }
        return null
      })}
    </>
  )
}

export default function AgentPanel({
  open,
  onOpenChange,
  docRef,
  docTitle,
}: {
  open: boolean
  onOpenChange: (v: boolean) => void
  docRef: string | null
  docTitle?: string
}) {
  const qc = useQueryClient()
  const [input, setInput] = useState("")
  const lastToolCount = useRef(0)

  const { messages, sendMessage, status, stop, error, clearError, setMessages } = useChat({
    id: "cissor-agent",
    transport,
    onError: (e) => toast.error(e.message),
    onFinish: () => invalidateDocQueries(qc),
  })

  // Replay-proof: refetch the doc after every completed tool call so the
  // editor reflects agent-driven edits as they land.
  const toolDoneCount = useMemo(
    () =>
      messages.reduce(
        (n, m) =>
          n +
          m.parts.filter(
            (p) => isToolPart(p) && (p.state === "output-available" || p.state === "output-error"),
          ).length,
        0,
      ),
    [messages],
  )
  useEffect(() => {
    if (toolDoneCount > lastToolCount.current) {
      invalidateDocQueries(qc)
    }
    lastToolCount.current = toolDoneCount
  }, [toolDoneCount, qc])

  const busy = status === "submitted" || status === "streaming"

  function submit(text: string) {
    const trimmed = text.trim()
    if (!trimmed || busy) return
    setInput("")
    sendMessage({ text: trimmed }, { body: { ref: docRef } })
  }

  return (
    <div
      className={cn(
        "fixed inset-y-0 right-0 z-40 w-[min(30rem,100vw)] transition-transform duration-200 ease-out",
        open ? "translate-x-0" : "translate-x-full",
      )}
      inert={!open}
    >
      <div className="flex h-full flex-col border-l bg-background shadow-xl">
        <header className="flex items-center gap-2 px-4 py-3">
          <Bot data-icon="inline-start" />
          <span className="font-semibold">cissor agent</span>
          {docRef && (
            <Badge variant="outline" className="max-w-40">
              <span className="truncate">{docTitle || shortId(docRef)}</span>
            </Badge>
          )}
          <span className="grow" />
          {messages.length > 0 && (
            <Button
              variant="ghost"
              size="icon"
              title="clear conversation"
              onClick={() => {
                if (busy) return
                setMessages([])
                lastToolCount.current = 0
              }}
            >
              <Eraser data-icon="inline-start" />
            </Button>
          )}
          <Button variant="ghost" size="icon" title="close panel" onClick={() => onOpenChange(false)}>
            <X data-icon="inline-start" />
          </Button>
        </header>
        <Separator />
        <Conversation className="min-h-0 grow">
          <ConversationContent>
            {messages.length === 0 ? (
              <ConversationEmptyState
                title="cissor agent"
                description="Ask the agent to inspect, trim, summarize, or publish the session you have open. It uses the same tools as the CLI — canonical sessions stay read-only."
                icon={<Bot className="size-8" />}
              />
            ) : (
              messages.map((m) => (
                <Message key={m.id} from={m.role}>
                  <MessageContent>
                    {m.role === "user" ? (
                      m.parts.map((part, i) =>
                        part.type === "text" ? (
                          <p key={i} className="whitespace-pre-wrap">
                            {part.text}
                          </p>
                        ) : null,
                      )
                    ) : (
                      <AssistantParts message={m} />
                    )}
                  </MessageContent>
                </Message>
              ))
            )}
          </ConversationContent>
          <ConversationScrollButton />
        </Conversation>
        <Separator />
        <div className="p-3">
          {error && (
            <div className="text-destructive mb-2 flex items-start gap-2 text-xs">
              <span className="min-w-0 grow break-words">{error.message}</span>
              <button className="underline" onClick={clearError}>
                dismiss
              </button>
            </div>
          )}
          <PromptInput onSubmit={() => submit(input)}>
            <PromptInputBody>
              <PromptInputTextarea
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder={
                  docRef
                    ? `e.g. trim the big tool outputs in ${shortId(docRef)}`
                    : "open a session in the editor, then ask the agent to diet it"
                }
              />
            </PromptInputBody>
            <PromptInputFooter>
              <span className="text-muted-foreground text-xs">tools run on the server, against cissor ops</span>
              <PromptInputSubmit type="submit" status={status} onStop={stop} disabled={!busy && !input.trim()} />
            </PromptInputFooter>
          </PromptInput>
        </div>
      </div>
    </div>
  )
}

function invalidateDocQueries(qc: ReturnType<typeof useQueryClient>) {
  qc.invalidateQueries({ queryKey: ["doc"] })
  qc.invalidateQueries({ queryKey: ["state"] })
}
