"use client";

import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen,
  Film,
  History,
  Image as ImageIcon,
  Layers,
  Music,
  Play,
  Plus,
  Radio,
  RotateCcw,
  Save,
  Scissors,
  Sparkles,
  Square,
  Volume2,
  Zap,
} from "lucide-react";
import { AgentCopilotPanel } from "@/components/agent-panel/AgentCopilotPanel";
import { BudgetPauseModal } from "@/components/budget-modal/BudgetPauseModal";
import { AppShell } from "@/components/layout/AppShell";
import { RenderPreviewPanel } from "@/components/workbench/RenderPreviewPanel";
import { ShotCard } from "@/components/workbench/ShotCard";
import { ApiError, apiFetch } from "@/lib/api";
import { readSSEStream } from "@/lib/sse";
import type {
  AsyncTask,
  BatchRun,
  BatchRunType,
  ContinuityContext,
  DraftRevision,
  Episode,
  RenderExport,
  Shot,
} from "@/lib/types";

export default function EpisodeWorkbenchPage() {
  const params = useParams<{ episodeId: string }>();
  const episodeId = params.episodeId;
  const router = useRouter();
  const queryClient = useQueryClient();

  const [activeTab, setActiveTab] = useState<"shots" | "renders" | "batches">("shots");
  const [executeInline, setExecuteInline] = useState(true);
  const [sseConnected, setSseConnected] = useState(false);
  const [showMemory, setShowMemory] = useState(false);
  const [showRevisions, setShowRevisions] = useState(false);
  const [dismissedBudgetBatchId, setDismissedBudgetBatchId] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const [scriptDraft, setScriptDraft] = useState("");
  const [scriptInitialized, setScriptInitialized] = useState(false);

  const { data: episode } = useQuery({
    queryKey: ["episode", episodeId],
    queryFn: () => apiFetch<Episode>(`/api/v1/episodes/${episodeId}`),
    enabled: Boolean(episodeId),
  });

  useEffect(() => {
    if (episode && !scriptInitialized) {
      setScriptDraft(episode.script_content);
      setScriptInitialized(true);
    }
  }, [episode, scriptInitialized]);

  const { data: siblingEpisodes = [] } = useQuery({
    queryKey: ["series-episodes", episode?.series_id],
    queryFn: () => apiFetch<Episode[]>(`/api/v1/series/${episode?.series_id}/episodes`),
    enabled: Boolean(episode?.series_id),
  });

  const { data: continuity } = useQuery({
    queryKey: ["episode-continuity", episodeId],
    queryFn: () => apiFetch<ContinuityContext>(`/api/v1/episodes/${episodeId}/continuity-context`),
    enabled: Boolean(episodeId) && showMemory,
  });

  const { data: revisions = [] } = useQuery({
    queryKey: ["episode-revisions", episodeId],
    queryFn: () => apiFetch<DraftRevision[]>(`/api/v1/episodes/${episodeId}/revisions`),
    enabled: Boolean(episodeId) && showRevisions,
  });

  const { data: shots = [] } = useQuery({
    queryKey: ["episode-shots", episodeId],
    queryFn: () => apiFetch<Shot[]>(`/api/v1/episodes/${episodeId}/shots`),
    enabled: Boolean(episodeId),
  });

  const { data: batches = [] } = useQuery({
    queryKey: ["episode-batches", episodeId],
    queryFn: () => apiFetch<BatchRun[]>(`/api/v1/episodes/${episodeId}/batches`),
    enabled: Boolean(episodeId),
  });

  const { data: renders = [] } = useQuery({
    queryKey: ["episode-renders", episodeId],
    queryFn: () => apiFetch<RenderExport[]>(`/api/v1/episodes/${episodeId}/renders`),
    enabled: Boolean(episodeId),
  });

  const refreshAll = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: ["episode", episodeId] });
    queryClient.invalidateQueries({ queryKey: ["episode-shots", episodeId] });
    queryClient.invalidateQueries({ queryKey: ["episode-batches", episodeId] });
    queryClient.invalidateQueries({ queryKey: ["episode-renders", episodeId] });
    queryClient.invalidateQueries({ queryKey: ["episode-proposals", episodeId] });
    queryClient.invalidateQueries({ queryKey: ["episode-approvals", episodeId] });
  }, [queryClient, episodeId]);

  // Real-time single-shot SSE subscription
  useEffect(() => {
    if (!episodeId) return;
    const controller = new AbortController();
    setSseConnected(true);

    readSSEStream(`/api/v1/episodes/${episodeId}/events?include_recent=false`, {
      signal: controller.signal,
      onEvent: (frame) => {
        if (frame.event === "shot_candidate_ready") {
          queryClient.invalidateQueries({ queryKey: ["episode-shots", episodeId] });
          queryClient.invalidateQueries({ queryKey: ["episode-batches", episodeId] });
        } else if (
          frame.event === "batch_status_changed" ||
          frame.event === "task_status_changed" ||
          frame.event === "budget_exceeded_paused" ||
          frame.event === "batch_budget_resumed"
        ) {
          if (frame.event === "budget_exceeded_paused") {
            setDismissedBudgetBatchId(null);
          }
          queryClient.invalidateQueries({ queryKey: ["episode-batches", episodeId] });
          queryClient.invalidateQueries({ queryKey: ["episode-shots", episodeId] });
        } else if (frame.event === "render_ready") {
          queryClient.invalidateQueries({ queryKey: ["episode-renders", episodeId] });
          setToast("MP4 成片已合成就绪，可切换至「成片预览」观看或下载！");
        } else if (frame.event === "proposal_created" || frame.event === "approval_requested") {
          queryClient.invalidateQueries({ queryKey: ["episode-proposals", episodeId] });
          queryClient.invalidateQueries({ queryKey: ["episode-approvals", episodeId] });
        }
      },
      onError: () => setSseConnected(false),
    });

    return () => {
      controller.abort();
      setSseConnected(false);
    };
  }, [episodeId, queryClient]);

  const latestBatch = batches[0];
  const pausedBudgetBatch = useMemo(
    () =>
      batches.find(
        (b) => b.status === "PAUSED_BUDGET_EXCEEDED" && b.id !== dismissedBudgetBatchId
      ) ?? null,
    [batches, dismissedBudgetBatchId]
  );

  // Map each shot_id to its latest task across recent batches
  const latestTaskByShot = useMemo(() => {
    const map = new Map<string, AsyncTask>();
    for (const batch of batches) {
      for (const task of batch.tasks) {
        if (task.shot_id && !map.has(task.shot_id)) {
          map.set(task.shot_id, task);
        }
      }
    }
    return map;
  }, [batches]);

  const saveScriptMutation = useMutation({
    mutationFn: () =>
      apiFetch<Episode>(`/api/v1/episodes/${episodeId}`, {
        method: "PATCH",
        body: JSON.stringify({
          script_content: scriptDraft,
          expected_version: episode?.version,
          change_summary: "工作台保存剧本草稿",
        }),
      }),
    onSuccess: () => {
      setToast("剧本草稿已保存并记录历史版本。");
      refreshAll();
    },
    onError: (err) => setToast(err instanceof ApiError ? err.message : "保存失败"),
  });

  const createNextEpisodeMutation = useMutation({
    mutationFn: () =>
      apiFetch<Episode>(`/api/v1/series/${episode?.series_id}/episodes`, {
        method: "POST",
        body: JSON.stringify({
          title: `第 ${(siblingEpisodes.length || 1) + 1} 集 · 续章`,
          script_content: "",
          workflow_mode: episode?.workflow_mode || "staged",
        }),
      }),
    onSuccess: (nextEp) => {
      setScriptInitialized(false);
      router.push(`/episodes/${nextEp.id}`);
    },
  });

  const addShotMutation = useMutation({
    mutationFn: () =>
      apiFetch<Shot>(`/api/v1/episodes/${episodeId}/shots`, {
        method: "POST",
        body: JSON.stringify({
          title: `第 ${shots.length + 1} 镜`,
          narration_or_dialogue: "新分镜旁白或角色台词...",
          visual_prompt: "cinematic anime dramatic shot",
          motion_mode: "ken_burns_2_5d",
          duration_sec: 3.0,
        }),
      }),
    onSuccess: () => refreshAll(),
  });

  const runBatchMutation = useMutation({
    mutationFn: (runType: BatchRunType) =>
      apiFetch<BatchRun>(`/api/v1/episodes/${episodeId}/batches`, {
        method: "POST",
        body: JSON.stringify({
          run_type: runType,
          execute_inline: executeInline,
        }),
      }),
    onSuccess: (batch) => {
      setDismissedBudgetBatchId(null);
      if (batch.status === "PAUSED_BUDGET_EXCEEDED") {
        setToast("触发两级预算护栏，批次已安全挂起，请确认是否追加额度继续。");
      } else {
        setToast(`批次 [${batch.run_type}] 状态：${batch.status}`);
      }
      refreshAll();
      if (batch.run_type === "render_mp4" || batch.run_type === "full_auto_pipeline") {
        setActiveTab("renders");
      }
    },
    onError: (err) => setToast(err instanceof ApiError ? err.message : "发起批次失败"),
  });

  const cancelBatchMutation = useMutation({
    mutationFn: (batchId: string) =>
      apiFetch<BatchRun>(`/api/v1/batches/${batchId}/cancel`, { method: "POST" }),
    onSuccess: () => {
      setToast("已发送取消信号：未执行镜头已终止，已完成镜头成果已保留。");
      refreshAll();
    },
  });

  const rollbackMutation = useMutation({
    mutationFn: (revisionId: string) =>
      apiFetch<Episode>(`/api/v1/episodes/${episodeId}/rollback/${revisionId}`, {
        method: "POST",
      }),
    onSuccess: (updated) => {
      setScriptDraft(updated.script_content);
      setToast(`已回滚至版本 v${updated.version}。`);
      refreshAll();
    },
  });

  return (
    <AppShell>
      <div className="mx-auto grid max-w-[1680px] grid-cols-1 xl:grid-cols-[1fr_410px]">
        {/* LEFT: Structured Workbench */}
        <div className="flex min-w-0 flex-col p-4 lg:p-6">
          {/* Top Episode Bar */}
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-slate-800 bg-[#121826] px-4 py-3">
            <div className="flex flex-wrap items-center gap-3">
              <select
                value={episodeId}
                onChange={(e) => {
                  setScriptInitialized(false);
                  router.push(`/episodes/${e.target.value}`);
                }}
                className="rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-sm font-semibold text-white outline-none focus:border-indigo-500"
              >
                {siblingEpisodes.map((ep) => (
                  <option key={ep.id} value={ep.id}>
                    第 {ep.episode_number} 集 · {ep.title}
                  </option>
                ))}
              </select>

              <button
                type="button"
                onClick={() => createNextEpisodeMutation.mutate()}
                className="flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1.5 text-xs text-slate-300 hover:border-indigo-500 hover:text-white"
              >
                <Plus className="h-3.5 w-3.5" />
                新建下一集
              </button>

              <button
                type="button"
                onClick={() => setShowMemory((v) => !v)}
                className={`flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs ${
                  showMemory
                    ? "bg-indigo-600 text-white"
                    : "border border-slate-700 text-slate-300 hover:bg-slate-800"
                }`}
              >
                <BookOpen className="h-3.5 w-3.5" />
                多集连载记忆
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-3 text-xs">
              <label className="flex cursor-pointer items-center gap-1.5 text-slate-300">
                <input
                  type="checkbox"
                  checked={executeInline}
                  onChange={(e) => setExecuteInline(e.target.checked)}
                  className="accent-indigo-500"
                />
                本地直跑（无需另起 Celery）
              </label>
              <span
                className={`flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] ${
                  sseConnected
                    ? "bg-emerald-500/15 text-emerald-300"
                    : "bg-slate-800 text-slate-400"
                }`}
              >
                <Radio className="h-3 w-3" />
                {sseConnected ? "单镜实时推送在线" : "SSE 重连中"}
              </span>
            </div>
          </div>

          {toast && (
            <div className="mb-4 flex items-center justify-between rounded-xl border border-indigo-500/40 bg-indigo-500/10 px-4 py-2 text-xs text-indigo-200">
              <span>{toast}</span>
              <button
                type="button"
                onClick={() => setToast(null)}
                className="text-slate-400 hover:text-white"
              >
                关闭
              </button>
            </div>
          )}

          {/* Pipeline Action Toolbar */}
          <div className="mb-4 flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={runBatchMutation.isPending}
              onClick={() => runBatchMutation.mutate("split_shots")}
              className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-indigo-500"
            >
              <Scissors className="h-3.5 w-3.5 text-indigo-400" />
              1. AI 拆解分镜
            </button>
            <button
              type="button"
              disabled={runBatchMutation.isPending}
              onClick={() => runBatchMutation.mutate("gen_images")}
              className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-indigo-500"
            >
              <ImageIcon className="h-3.5 w-3.5 text-emerald-400" />
              2. 批量生图
            </button>
            <button
              type="button"
              disabled={runBatchMutation.isPending}
              onClick={() => runBatchMutation.mutate("gen_videos")}
              className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-indigo-500"
            >
              <Film className="h-3.5 w-3.5 text-sky-400" />
              3. 批量动效/I2V
            </button>
            <button
              type="button"
              disabled={runBatchMutation.isPending}
              onClick={() => runBatchMutation.mutate("gen_audio")}
              className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-indigo-500"
            >
              <Volume2 className="h-3.5 w-3.5 text-violet-400" />
              4. 批量配音
            </button>
            <button
              type="button"
              disabled={runBatchMutation.isPending}
              onClick={() => runBatchMutation.mutate("gen_bgm")}
              className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:border-indigo-500"
            >
              <Music className="h-3.5 w-3.5 text-pink-400" />
              AI 生成 BGM
            </button>
            <button
              type="button"
              disabled={runBatchMutation.isPending}
              onClick={() => runBatchMutation.mutate("render_mp4")}
              className="flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500"
            >
              <Play className="h-3.5 w-3.5" />
              5. 合成 MP4
            </button>
            <button
              type="button"
              disabled={runBatchMutation.isPending}
              onClick={() => runBatchMutation.mutate("full_auto_pipeline")}
              className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
            >
              <Zap className="h-3.5 w-3.5" />
              全自动一条龙
            </button>

            {latestBatch &&
              ["QUEUED", "RUNNING", "PAUSED_BUDGET_EXCEEDED"].includes(latestBatch.status) && (
                <button
                  type="button"
                  onClick={() => cancelBatchMutation.mutate(latestBatch.id)}
                  className="ml-auto flex items-center gap-1 rounded-lg bg-rose-600/90 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-500"
                >
                  <Square className="h-3 w-3" />
                  一键取消当前批次
                </button>
              )}
          </div>

          {/* Collapsible Multi-Episode Continuity Memory */}
          {showMemory && continuity && (
            <div className="mb-4 rounded-2xl border border-indigo-500/30 bg-[#121826] p-4 text-xs">
              <h3 className="mb-2 flex items-center gap-1.5 font-semibold text-indigo-300">
                <Sparkles className="h-4 w-4" />
                跨集连载结构化记忆（第 {continuity.current_episode_number} 集承接上下文）
              </h3>
              <div className="grid gap-3 md:grid-cols-2">
                <div className="rounded-lg bg-slate-900/90 p-3">
                  <div className="mb-1 text-[11px] font-medium text-slate-400">
                    前序剧集剧情摘要（{continuity.previous_episode_recaps.length} 集）
                  </div>
                  {continuity.previous_episode_recaps.length === 0 ? (
                    <p className="text-slate-500">当前为开篇集，无前序剧集摘要。</p>
                  ) : (
                    continuity.previous_episode_recaps.map((r) => (
                      <div key={r.episode_id} className="mb-1.5 text-slate-300">
                        <strong>第 {r.episode_number} 集：</strong>
                        {JSON.stringify(r.recap_summary)}
                      </div>
                    ))
                  )}
                </div>
                <div className="rounded-lg bg-slate-900/90 p-3">
                  <div className="mb-1 text-[11px] font-medium text-slate-400">
                    最新角色状态快照 & 绑定资产
                  </div>
                  <pre className="max-h-28 overflow-auto whitespace-pre-wrap text-[11px] text-slate-300">
                    {JSON.stringify(
                      {
                        character_states: continuity.latest_character_states,
                        bound_assets: continuity.bound_assets.map((a) => a.name),
                      },
                      null,
                      2
                    )}
                  </pre>
                </div>
              </div>
            </div>
          )}

          {/* Script Editor */}
          <div className="mb-5 rounded-2xl border border-slate-800 bg-[#121826] p-4">
            <div className="mb-2 flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-300">
                本集剧本草稿（v{episode?.version ?? 1} · 每行可自动拆分为一个分镜）
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setShowRevisions((v) => !v)}
                  className="flex items-center gap-1 text-xs text-slate-400 hover:text-indigo-300"
                >
                  <History className="h-3.5 w-3.5" />
                  历史草稿回滚
                </button>
                <button
                  type="button"
                  onClick={() => saveScriptMutation.mutate()}
                  disabled={saveScriptMutation.isPending}
                  className="flex items-center gap-1 rounded-lg bg-slate-800 px-3 py-1 text-xs text-white hover:bg-indigo-600"
                >
                  <Save className="h-3.5 w-3.5" />
                  保存草稿
                </button>
              </div>
            </div>
            <textarea
              rows={3}
              value={scriptDraft}
              onChange={(e) => setScriptDraft(e.target.value)}
              placeholder="输入本集剧本内容，每行一段镜头描述或对白..."
              className="w-full rounded-xl border border-slate-800 bg-slate-950/80 p-3 text-xs leading-relaxed text-slate-200 outline-none focus:border-indigo-500"
            />
            {showRevisions && revisions.length > 0 && (
              <div className="mt-3 space-y-1.5 border-t border-slate-800 pt-2">
                {revisions.map((rev) => (
                  <div
                    key={rev.id}
                    className="flex items-center justify-between rounded-lg bg-slate-900 px-3 py-1.5 text-xs"
                  >
                    <span className="text-slate-300">
                      v{rev.version_number} · {rev.change_summary} ({rev.change_source})
                    </span>
                    <button
                      type="button"
                      onClick={() => rollbackMutation.mutate(rev.id)}
                      className="flex items-center gap-1 text-indigo-300 hover:text-indigo-200"
                    >
                      <RotateCcw className="h-3 w-3" /> 回滚此版
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Tabs */}
          <div className="mb-4 flex items-center justify-between border-b border-slate-800 pb-2">
            <div className="flex gap-2">
              <button
                type="button"
                onClick={() => setActiveTab("shots")}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                  activeTab === "shots"
                    ? "bg-indigo-600 text-white"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                <Layers className="mr-1 inline h-3.5 w-3.5" />
                分镜看板与抽卡（{shots.length}）
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("renders")}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                  activeTab === "renders"
                    ? "bg-indigo-600 text-white"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                <Film className="mr-1 inline h-3.5 w-3.5" />
                成片 MP4 预览与下载（{renders.length}）
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("batches")}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
                  activeTab === "batches"
                    ? "bg-indigo-600 text-white"
                    : "text-slate-400 hover:text-white"
                }`}
              >
                异步批次与租约状态（{batches.length}）
              </button>
            </div>
            {activeTab === "shots" && (
              <button
                type="button"
                onClick={() => addShotMutation.mutate()}
                className="flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:border-indigo-500 hover:text-white"
              >
                <Plus className="h-3.5 w-3.5" /> 新增分镜
              </button>
            )}
          </div>

          {activeTab === "shots" && (
            <div className="space-y-3">
              {shots.length === 0 ? (
                <div className="rounded-2xl border border-dashed border-slate-800 py-14 text-center text-sm text-slate-500">
                  暂无分镜。点击上方「1. AI 拆解分镜」或「新增分镜」开始创作。
                </div>
              ) : (
                shots.map((shot) => (
                  <ShotCard
                    key={shot.id}
                    shot={shot}
                    latestTask={latestTaskByShot.get(shot.id)}
                    executeInline={executeInline}
                    onChanged={refreshAll}
                  />
                ))
              )}
            </div>
          )}

          {activeTab === "renders" && <RenderPreviewPanel renders={renders} />}

          {activeTab === "batches" && (
            <div className="space-y-3">
              {batches.map((b) => (
                <div
                  key={b.id}
                  className="rounded-xl border border-slate-800 bg-[#121826] p-4 text-xs"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="font-semibold text-white">{b.run_type}</span>
                      <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-slate-300">
                        {b.workflow_mode}
                      </span>
                      <span
                        className={`rounded px-2 py-0.5 text-[10px] font-semibold ${
                          b.status === "COMPLETED"
                            ? "bg-emerald-500/20 text-emerald-300"
                            : b.status === "PAUSED_BUDGET_EXCEEDED"
                              ? "bg-amber-500/20 text-amber-300"
                              : b.status === "PARTIAL_SUCCESS"
                                ? "bg-sky-500/20 text-sky-300"
                                : "bg-slate-800 text-slate-300"
                        }`}
                      >
                        {b.status}
                      </span>
                    </div>
                    <span className="text-slate-400">
                      成功 {b.succeeded_items}/{b.total_items} · 失败 {b.failed_items} · 已花 $
                      {Number(b.budget_spent_usd).toFixed(4)} / $
                      {(Number(b.budget_limit_usd) + Number(b.budget_extra_approved_usd)).toFixed(2)}
                    </span>
                  </div>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {b.tasks.map((t) => (
                      <span
                        key={t.id}
                        className="rounded border border-slate-800 bg-slate-900 px-2 py-0.5 text-[10px] text-slate-300"
                      >
                        {t.task_type} · {t.status} · epoch={t.lease_epoch}
                        {t.recovery_count > 0 && ` · 自愈×${t.recovery_count}`}
                      </span>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* RIGHT: Docked Agent Copilot Pane */}
        <AgentCopilotPanel
          episodeId={episodeId}
          executeInline={executeInline}
          onWorkbenchMutated={refreshAll}
        />
      </div>

      {/* Global Two-Tier Budget Exceeded Pause/Resume Modal */}
      {pausedBudgetBatch && (
        <BudgetPauseModal
          batch={pausedBudgetBatch}
          executeInline={executeInline}
          onClose={() => setDismissedBudgetBatchId(pausedBudgetBatch.id)}
          onResumed={() => {
            setDismissedBudgetBatchId(null);
            refreshAll();
          }}
        />
      )}
    </AppShell>
  );
}
