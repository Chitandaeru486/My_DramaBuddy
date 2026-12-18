"use client";

import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertOctagon,
  Bot,
  Check,
  GitCompareArrows,
  Send,
  ShieldAlert,
  Sparkles,
  Wrench,
  X,
} from "lucide-react";
import { ApiError, apiFetch } from "@/lib/api";
import { readSSEStream } from "@/lib/sse";
import type {
  AgentMessage,
  AgentThread,
  ApprovalRequest,
  ChangeProposal,
} from "@/lib/types";

interface AgentCopilotPanelProps {
  episodeId: string;
  executeInline: boolean;
  onWorkbenchMutated: () => void;
}

const QUICK_PROMPTS = [
  "请查看当前分镜并把前两镜改暗黑雨夜风格",
  "帮我批量生图",
  "启动全自动一条龙出片",
];

export function AgentCopilotPanel({
  episodeId,
  executeInline,
  onWorkbenchMutated,
}: AgentCopilotPanelProps) {
  const queryClient = useQueryClient();
  const [threadId, setThreadId] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [liveSteps, setLiveSteps] = useState<string[]>([]);
  const [feedbackBanner, setFeedbackBanner] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const { data: threads = [] } = useQuery({
    queryKey: ["agent-threads", episodeId],
    queryFn: () => apiFetch<AgentThread[]>(`/api/v1/episodes/${episodeId}/agent/threads`),
  });

  useEffect(() => {
    if (threads.length > 0 && !threadId) {
      setThreadId(threads[0].id);
    }
  }, [threads, threadId]);

  const { data: messages = [] } = useQuery({
    queryKey: ["agent-messages", threadId],
    queryFn: () => apiFetch<AgentMessage[]>(`/api/v1/agent/threads/${threadId}/messages`),
    enabled: Boolean(threadId),
  });

  const { data: proposals = [] } = useQuery({
    queryKey: ["episode-proposals", episodeId],
    queryFn: () => apiFetch<ChangeProposal[]>(`/api/v1/episodes/${episodeId}/proposals`),
  });

  const { data: approvals = [] } = useQuery({
    queryKey: ["episode-approvals", episodeId],
    queryFn: () => apiFetch<ApprovalRequest[]>(`/api/v1/approvals?episode_id=${episodeId}`),
  });

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, liveSteps.length]);

  async function ensureThread(): Promise<string> {
    if (threadId) return threadId;
    const created = await apiFetch<AgentThread>(`/api/v1/episodes/${episodeId}/agent/threads`, {
      method: "POST",
      body: JSON.stringify({ title: "剧集创作副驾驶" }),
    });
    setThreadId(created.id);
    queryClient.invalidateQueries({ queryKey: ["agent-threads", episodeId] });
    return created.id;
  }

  async function handleSend(textToSend?: string) {
    const content = (textToSend ?? input).trim();
    if (!content || streaming) return;

    setInput("");
    setFeedbackBanner(null);
    setStreaming(true);
    setLiveSteps(["正在连接副驾驶并校验护栏..."]);

    try {
      const tid = await ensureThread();
      await readSSEStream(`/api/v1/agent/threads/${tid}/chat/stream`, {
        method: "POST",
        body: { message: content },
        onEvent: (frame) => {
          const data = (frame.data || {}) as Record<string, unknown>;
          if (frame.event === "step_thinking") {
            setLiveSteps((prev) => [...prev, `第 ${data.step} 步推理中...`]);
          } else if (frame.event === "tool_call") {
            setLiveSteps((prev) => [...prev, `调用工具：${String(data.tool_name)}`]);
          } else if (frame.event === "proposal_card") {
            setLiveSteps((prev) => [...prev, "已生成结构化 Diff 变更预览卡片（待确认应用）"]);
          } else if (frame.event === "approval_card") {
            setLiveSteps((prev) => [...prev, "命中高风险 L2 策略，已生成人工审批卡片"]);
          } else if (frame.event === "guardrail_triggered") {
            setLiveSteps((prev) => [
              ...prev,
              `护栏熔断触发：${String(data.reason)}`,
            ]);
          }
        },
        onError: (err) => setFeedbackBanner(err.message),
      });

      queryClient.invalidateQueries({ queryKey: ["agent-messages", tid] });
      queryClient.invalidateQueries({ queryKey: ["episode-proposals", episodeId] });
      queryClient.invalidateQueries({ queryKey: ["episode-approvals", episodeId] });
      queryClient.invalidateQueries({ queryKey: ["approvals", "PENDING"] });
    } catch (err) {
      setFeedbackBanner(err instanceof Error ? err.message : "发送失败");
    } finally {
      setStreaming(false);
      setLiveSteps([]);
    }
  }

  const applyProposalMutation = useMutation({
    mutationFn: (proposalId: string) =>
      apiFetch<ChangeProposal>(`/api/v1/proposals/${proposalId}/apply`, { method: "POST" }),
    onSuccess: () => {
      setFeedbackBanner("已通过乐观锁校验，变更已原子落库并留档草稿历史。");
      queryClient.invalidateQueries({ queryKey: ["episode-proposals", episodeId] });
      onWorkbenchMutated();
    },
    onError: (err) => {
      setFeedbackBanner(
        err instanceof ApiError ? err.message : "应用提案失败（可能发生版本冲突）。"
      );
      queryClient.invalidateQueries({ queryKey: ["episode-proposals", episodeId] });
    },
  });

  const rejectProposalMutation = useMutation({
    mutationFn: (proposalId: string) =>
      apiFetch<ChangeProposal>(`/api/v1/proposals/${proposalId}/reject`, {
        method: "POST",
        body: JSON.stringify({ reason: "用户手动拒绝" }),
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["episode-proposals", episodeId] });
    },
  });

  const decideApprovalMutation = useMutation({
    mutationFn: ({ id, approve }: { id: string; approve: boolean }) =>
      apiFetch<ApprovalRequest>(`/api/v1/approvals/${id}/decide`, {
        method: "POST",
        body: JSON.stringify({
          approve,
          decision_note: approve ? "工作台确认批准" : "工作台拒绝执行",
          execute_inline: executeInline,
        }),
      }),
    onSuccess: (res) => {
      setFeedbackBanner(
        res.status === "EXECUTED"
          ? `已批准并执行（${res.title}）。`
          : `审批单状态已更新：${res.status}`
      );
      queryClient.invalidateQueries({ queryKey: ["episode-approvals", episodeId] });
      queryClient.invalidateQueries({ queryKey: ["approvals", "PENDING"] });
      onWorkbenchMutated();
    },
    onError: (err) => {
      setFeedbackBanner(err instanceof ApiError ? err.message : "审批操作失败。");
    },
  });

  const pendingProposals = proposals.filter((p) => p.status === "PENDING");
  const pendingApprovals = approvals.filter((a) => a.status === "PENDING");

  return (
    <aside className="flex h-[calc(100vh-3.5rem)] flex-col border-l border-slate-800 bg-[#0f1523]">
      {/* Header */}
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
        <div className="flex items-center gap-2">
          <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-indigo-500/20 text-indigo-400">
            <Bot className="h-4 w-4" />
          </span>
          <div>
            <h2 className="text-sm font-semibold text-white">AI Agent 副驾驶</h2>
            <p className="text-[10px] text-slate-400">
              L1 Diff 提案确认 · L2 审批防线 · 四道防死循环护栏
            </p>
          </div>
        </div>
      </div>

      {/* Scrollable timeline + actionable cards */}
      <div className="flex-1 space-y-3 overflow-y-auto px-4 py-3">
        {feedbackBanner && (
          <div className="rounded-lg border border-indigo-500/30 bg-indigo-500/10 px-3 py-2 text-xs text-indigo-200">
            {feedbackBanner}
          </div>
        )}

        {/* Pending HITL L2 Approvals */}
        {pendingApprovals.map((appr) => (
          <div
            key={appr.id}
            className="rounded-xl border border-amber-500/50 bg-amber-500/5 p-3 text-xs"
          >
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="flex items-center gap-1 font-semibold text-amber-300">
                <ShieldAlert className="h-4 w-4" />
                {appr.title}
              </span>
              <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-bold text-amber-200">
                {appr.risk_level} · 预估 ${Number(appr.estimated_cost_usd).toFixed(4)}
              </span>
            </div>
            <p className="text-slate-300">{appr.summary}</p>
            <div className="mt-2.5 flex justify-end gap-2">
              <button
                type="button"
                disabled={decideApprovalMutation.isPending}
                onClick={() => decideApprovalMutation.mutate({ id: appr.id, approve: false })}
                className="flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-slate-300 hover:bg-slate-800"
              >
                <X className="h-3.5 w-3.5" /> 拒绝
              </button>
              <button
                type="button"
                disabled={decideApprovalMutation.isPending}
                onClick={() => decideApprovalMutation.mutate({ id: appr.id, approve: true })}
                className="flex items-center gap-1 rounded-lg bg-amber-500 px-3 py-1 font-semibold text-slate-950 hover:bg-amber-400"
              >
                <Check className="h-3.5 w-3.5" /> 批准执行
              </button>
            </div>
          </div>
        ))}

        {/* Pending L1 Diff Change Proposals */}
        {pendingProposals.map((prop) => (
          <div
            key={prop.id}
            className="rounded-xl border border-indigo-500/40 bg-indigo-500/5 p-3 text-xs"
          >
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="flex items-center gap-1 font-semibold text-indigo-300">
                <GitCompareArrows className="h-4 w-4" />
                变更预览（Diff 提案）
              </span>
              {prop.has_user_edited_overwrite && (
                <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-300">
                  含已精修镜头
                </span>
              )}
            </div>
            <p className="mb-2 text-slate-300">{prop.summary}</p>
            <div className="max-h-48 space-y-2 overflow-y-auto">
              {prop.diff_payload_json.map((item) => (
                <div
                  key={item.target_id}
                  className="rounded-lg border border-slate-800 bg-slate-950/70 p-2"
                >
                  <div className="mb-1 text-[11px] font-medium text-slate-200">{item.label}</div>
                  {item.fields.map((f) => (
                    <div key={f.field} className="mt-1 space-y-0.5 text-[11px]">
                      <div className="text-slate-500">{f.field}:</div>
                      <div className="rounded bg-rose-500/10 px-1.5 py-0.5 text-rose-300 line-through">
                        {String(f.before)}
                      </div>
                      <div className="rounded bg-emerald-500/10 px-1.5 py-0.5 text-emerald-300">
                        {String(f.after)}
                      </div>
                    </div>
                  ))}
                </div>
              ))}
            </div>
            <div className="mt-2.5 flex justify-end gap-2">
              <button
                type="button"
                disabled={rejectProposalMutation.isPending}
                onClick={() => rejectProposalMutation.mutate(prop.id)}
                className="rounded-lg border border-slate-700 px-2.5 py-1 text-slate-300 hover:bg-slate-800"
              >
                忽略
              </button>
              <button
                type="button"
                disabled={applyProposalMutation.isPending}
                onClick={() => applyProposalMutation.mutate(prop.id)}
                className="flex items-center gap-1 rounded-lg bg-indigo-600 px-3 py-1 font-medium text-white hover:bg-indigo-500"
              >
                <Check className="h-3.5 w-3.5" /> 应用到分镜表
              </button>
            </div>
          </div>
        ))}

        {/* Chat message history */}
        {messages.length === 0 && !streaming && (
          <div className="rounded-xl border border-dashed border-slate-800 p-4 text-center text-xs text-slate-400">
            <Sparkles className="mx-auto mb-2 h-5 w-5 text-indigo-400" />
            你可以让我优化分镜提示词（先看 Diff 再应用），或发起批量出图/生视频（先审批费用再执行）。
          </div>
        )}

        {messages.map((m) => {
          if (m.role === "tool") {
            return (
              <div
                key={m.id}
                className="rounded-lg border border-slate-800/80 bg-slate-900/60 px-2.5 py-1.5 text-[11px] text-slate-400"
              >
                <Wrench className="mr-1 inline h-3 w-3 text-indigo-400" />
                工具 <code className="text-indigo-300">{m.tool_name}</code> · Step {m.step_index}
              </div>
            );
          }
          const isUser = m.role === "user";
          return (
            <div key={m.id} className={`flex ${isUser ? "justify-end" : "justify-start"}`}>
              <div
                className={`max-w-[90%] rounded-xl px-3 py-2 text-xs leading-relaxed ${
                  isUser
                    ? "bg-indigo-600 text-white"
                    : "border border-slate-800 bg-[#151d2e] text-slate-200"
                }`}
              >
                {m.guardrail_event && (
                  <div className="mb-1.5 flex items-center gap-1 rounded bg-rose-500/15 px-2 py-0.5 text-[10px] font-semibold text-rose-300">
                    <AlertOctagon className="h-3 w-3" />
                    护栏触发：{m.guardrail_event}
                  </div>
                )}
                <div className="whitespace-pre-wrap">{m.content}</div>
              </div>
            </div>
          );
        })}

        {streaming && liveSteps.length > 0 && (
          <div className="rounded-xl border border-indigo-500/30 bg-indigo-500/5 p-3 text-xs text-indigo-200">
            {liveSteps.map((s, idx) => (
              <div key={idx} className="text-[11px]">
                • {s}
              </div>
            ))}
          </div>
        )}
        <div ref={bottomRef} />
      </div>

      {/* Quick prompts & composer */}
      <div className="border-t border-slate-800 p-3">
        <div className="mb-2 flex flex-wrap gap-1.5">
          {QUICK_PROMPTS.map((qp) => (
            <button
              key={qp}
              type="button"
              disabled={streaming}
              onClick={() => handleSend(qp)}
              className="rounded-full border border-slate-800 bg-slate-900 px-2.5 py-1 text-[10px] text-slate-300 transition hover:border-indigo-500/50 hover:text-indigo-200"
            >
              {qp}
            </button>
          ))}
        </div>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            handleSend();
          }}
          className="flex gap-2"
        >
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="输入创作指令，例如：把第1到2镜改暗黑雨夜..."
            className="flex-1 rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white outline-none focus:border-indigo-500"
          />
          <button
            type="submit"
            disabled={streaming || !input.trim()}
            className="flex items-center justify-center rounded-xl bg-indigo-600 px-3.5 text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            <Send className="h-4 w-4" />
          </button>
        </form>
      </div>
    </aside>
  );
}
