"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Film,
  History,
  Image as ImageIcon,
  RefreshCw,
  Save,
  Trash2,
  Volume2,
} from "lucide-react";
import { apiFetch } from "@/lib/api";
import type { AsyncTask, GenerationCandidate, MotionMode, Shot } from "@/lib/types";
import { useAuthenticatedMediaUrl } from "@/lib/use-auth-media";

interface ShotCardProps {
  shot: Shot;
  latestTask?: AsyncTask;
  executeInline: boolean;
  onChanged: () => void;
}

export function ShotCard({ shot, latestTask, executeInline, onChanged }: ShotCardProps) {
  const queryClient = useQueryClient();
  const [title, setTitle] = useState(shot.title);
  const [dialogue, setDialogue] = useState(shot.narration_or_dialogue);
  const [visualPrompt, setVisualPrompt] = useState(shot.visual_prompt);
  const [motionMode, setMotionMode] = useState<MotionMode>(shot.motion_mode);
  const [showCandidates, setShowCandidates] = useState(false);

  const imageUrl = useAuthenticatedMediaUrl(
    shot.selected_image_candidate_id
      ? `/api/v1/candidates/${shot.selected_image_candidate_id}/file`
      : null
  );
  const videoUrl = useAuthenticatedMediaUrl(
    shot.selected_video_candidate_id
      ? `/api/v1/candidates/${shot.selected_video_candidate_id}/file`
      : null
  );
  const ttsUrl = useAuthenticatedMediaUrl(
    shot.selected_tts_candidate_id
      ? `/api/v1/candidates/${shot.selected_tts_candidate_id}/file`
      : null
  );

  const { data: candidates = [] } = useQuery({
    queryKey: ["shot-candidates", shot.id],
    queryFn: () => apiFetch<GenerationCandidate[]>(`/api/v1/shots/${shot.id}/candidates`),
    enabled: showCandidates,
  });

  const saveMutation = useMutation({
    mutationFn: () =>
      apiFetch<Shot>(`/api/v1/shots/${shot.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          title,
          narration_or_dialogue: dialogue,
          visual_prompt: visualPrompt,
          motion_mode: motionMode,
          expected_version: shot.version,
          change_summary: "工作台手动修改分镜",
        }),
      }),
    onSuccess: () => {
      onChanged();
    },
  });

  const retryTaskMutation = useMutation({
    mutationFn: (taskId: string) =>
      apiFetch(`/api/v1/tasks/${taskId}/retry`, {
        method: "POST",
        body: JSON.stringify({ execute_inline: executeInline }),
      }),
    onSuccess: () => {
      onChanged();
      queryClient.invalidateQueries({ queryKey: ["shot-candidates", shot.id] });
    },
  });

  const selectCandidateMutation = useMutation({
    mutationFn: (candidateId: string) =>
      apiFetch(`/api/v1/shots/${shot.id}/candidates/${candidateId}/select`, {
        method: "POST",
      }),
    onSuccess: () => {
      onChanged();
      queryClient.invalidateQueries({ queryKey: ["shot-candidates", shot.id] });
    },
  });

  const deleteCandidateMutation = useMutation({
    mutationFn: ({ id, hard }: { id: string; hard: boolean }) =>
      apiFetch<void>(`/api/v1/candidates/${id}?hard_delete=${hard}`, {
        method: "DELETE",
      }),
    onSuccess: () => {
      onChanged();
      queryClient.invalidateQueries({ queryKey: ["shot-candidates", shot.id] });
    },
  });

  const isFailed = latestTask?.status === "FAILED";
  const isRunning =
    latestTask &&
    ["QUEUED", "CLAIMED", "SUBMITTING", "POLLING", "RETRY_WAIT"].includes(latestTask.status);

  return (
    <div
      className={`rounded-xl border bg-[#121826] p-4 transition ${
        isFailed
          ? "border-rose-500/60 shadow-lg shadow-rose-500/10"
          : isRunning
            ? "border-indigo-500/60"
            : "border-slate-800 hover:border-slate-700"
      }`}
    >
      <div className="flex flex-col gap-4 lg:flex-row">
        {/* Media preview slot */}
        <div className="w-full shrink-0 lg:w-56">
          <div className="relative overflow-hidden rounded-lg border border-slate-800 bg-slate-950 aspect-video">
            {videoUrl ? (
              <video
                src={videoUrl}
                controls
                muted
                className="h-full w-full object-cover"
              />
            ) : imageUrl ? (
              <img
                src={imageUrl}
                alt={shot.title}
                className="h-full w-full object-cover"
              />
            ) : (
              <div className="flex h-full flex-col items-center justify-center gap-1 text-xs text-slate-600">
                <ImageIcon className="h-6 w-6" />
                <span>待生成画面</span>
              </div>
            )}

            <span className="absolute left-2 top-2 rounded bg-black/75 px-1.5 py-0.5 text-[10px] font-semibold text-white">
              #{shot.order_index}
            </span>
            {latestTask && (
              <span
                className={`absolute right-2 top-2 rounded px-1.5 py-0.5 text-[10px] font-medium ${
                  latestTask.status === "SUCCEEDED"
                    ? "bg-emerald-500/90 text-slate-950"
                    : latestTask.status === "FAILED"
                      ? "bg-rose-600 text-white"
                      : latestTask.status === "PAUSED_BUDGET"
                        ? "bg-amber-500 text-slate-950"
                        : "bg-indigo-600 text-white"
                }`}
              >
                {latestTask.status}
              </span>
            )}
          </div>

          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[10px] text-slate-400">
            {shot.selected_image_candidate_id && (
              <span className="flex items-center gap-0.5 rounded bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">
                <ImageIcon className="h-3 w-3" /> 图
              </span>
            )}
            {shot.selected_video_candidate_id && (
              <span className="flex items-center gap-0.5 rounded bg-sky-500/15 px-1.5 py-0.5 text-sky-300">
                <Film className="h-3 w-3" /> 视频
              </span>
            )}
            {shot.selected_tts_candidate_id && (
              <span className="flex items-center gap-0.5 rounded bg-violet-500/15 px-1.5 py-0.5 text-violet-300">
                <Volume2 className="h-3 w-3" /> 配音
              </span>
            )}
            <span className="ml-auto text-slate-500">v{shot.version}</span>
          </div>

          {ttsUrl && <audio controls src={ttsUrl} className="mt-2 h-7 w-full" />}
        </div>

        {/* Editable structured fields */}
        <div className="flex-1 space-y-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className="flex-1 rounded-lg border border-slate-800 bg-slate-900/90 px-2.5 py-1 text-sm font-medium text-white outline-none focus:border-indigo-500"
            />
            <select
              value={motionMode}
              onChange={(e) => setMotionMode(e.target.value as MotionMode)}
              title="按镜选择镜头动态化模式"
              className="rounded-lg border border-slate-700 bg-slate-900 px-2 py-1 text-xs text-slate-200"
            >
              <option value="ken_burns_2_5d">2.5D 运镜（低成本）</option>
              <option value="i2v">图生视频 I2V（高动态）</option>
              <option value="static">静态分镜</option>
            </select>
            <button
              type="button"
              onClick={() => saveMutation.mutate()}
              disabled={saveMutation.isPending}
              className="flex items-center gap-1 rounded-lg bg-slate-800 px-2.5 py-1 text-xs text-slate-200 hover:bg-indigo-600 hover:text-white"
            >
              <Save className="h-3.5 w-3.5" />
              {saveMutation.isPending ? "保存中" : "保存"}
            </button>
          </div>

          <div className="grid gap-2 md:grid-cols-2">
            <div>
              <label className="mb-0.5 block text-[11px] text-slate-500">旁白 / 角色台词</label>
              <textarea
                rows={2}
                value={dialogue}
                onChange={(e) => setDialogue(e.target.value)}
                className="w-full rounded-lg border border-slate-800 bg-slate-900/80 px-2.5 py-1.5 text-xs text-slate-200 outline-none focus:border-indigo-500"
              />
            </div>
            <div>
              <label className="mb-0.5 block text-[11px] text-slate-500">画面提示词 Prompt</label>
              <textarea
                rows={2}
                value={visualPrompt}
                onChange={(e) => setVisualPrompt(e.target.value)}
                className="w-full rounded-lg border border-slate-800 bg-slate-900/80 px-2.5 py-1.5 text-xs text-slate-200 outline-none focus:border-indigo-500"
              />
            </div>
          </div>

          {isFailed && latestTask && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              <div className="flex items-center gap-1.5">
                <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
                <span>
                  <strong>[{latestTask.error_code || "FAILED"}]</strong>{" "}
                  {latestTask.error_message || "生成失败，请微调提示词后单镜重试。"}
                </span>
              </div>
              <button
                type="button"
                disabled={retryTaskMutation.isPending}
                onClick={() => retryTaskMutation.mutate(latestTask.id)}
                className="flex items-center gap-1 rounded-md bg-rose-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-rose-500"
              >
                <RefreshCw className="h-3 w-3" />
                单镜一键重试
              </button>
            </div>
          )}

          <div className="flex items-center justify-between pt-1 text-xs">
            <span className="text-[11px] text-slate-500">
              时长 {shot.duration_sec}s · 情绪 {shot.emotion}
              {shot.is_user_edited && " · 已人工精修"}
            </span>
            <button
              type="button"
              onClick={() => setShowCandidates((v) => !v)}
              className="flex items-center gap-1 text-xs text-indigo-300 hover:text-indigo-200"
            >
              <History className="h-3.5 w-3.5" />
              抽卡候选与参数
              {showCandidates ? (
                <ChevronUp className="h-3.5 w-3.5" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5" />
              )}
            </button>
          </div>
        </div>
      </div>

      {showCandidates && (
        <div className="mt-4 border-t border-slate-800 pt-3">
          {candidates.length === 0 ? (
            <p className="text-xs text-slate-500">暂无抽卡候选记录。</p>
          ) : (
            <div className="space-y-2">
              {candidates.map((c) => {
                const isSelected =
                  c.id === shot.selected_image_candidate_id ||
                  c.id === shot.selected_video_candidate_id ||
                  c.id === shot.selected_tts_candidate_id;
                return (
                  <div
                    key={c.id}
                    className={`flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs ${
                      isSelected
                        ? "border-emerald-500/40 bg-emerald-500/5"
                        : "border-slate-800 bg-slate-900/70"
                    }`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-slate-300">
                          {c.media_type}
                        </span>
                        <span className="font-medium text-slate-200">
                          {c.provider}/{c.model_name}
                        </span>
                        <span className="text-slate-500">
                          {c.latency_ms ?? 0}ms · ${Number(c.estimated_cost_usd).toFixed(4)}
                        </span>
                        {isSelected && (
                          <span className="flex items-center gap-0.5 text-[10px] text-emerald-400">
                            <CheckCircle2 className="h-3 w-3" /> 当前选用
                          </span>
                        )}
                      </div>
                      <p className="mt-0.5 truncate text-[11px] text-slate-400">
                        {c.status === "failed"
                          ? `[${c.error_code}] ${c.error_message}`
                          : `Prompt: ${c.prompt_snapshot || "(无)"} | Params: ${JSON.stringify(c.params_json)}`}
                      </p>
                    </div>
                    <div className="flex items-center gap-1.5">
                      {c.status === "succeeded" && !isSelected && (
                        <button
                          type="button"
                          onClick={() => selectCandidateMutation.mutate(c.id)}
                          className="rounded bg-indigo-600/80 px-2 py-1 text-[11px] text-white hover:bg-indigo-500"
                        >
                          选用此版
                        </button>
                      )}
                      <button
                        type="button"
                        title="物理删除该版本与底层文件"
                        onClick={() => deleteCandidateMutation.mutate({ id: c.id, hard: true })}
                        className="rounded p-1 text-slate-400 hover:bg-rose-500/15 hover:text-rose-400"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
