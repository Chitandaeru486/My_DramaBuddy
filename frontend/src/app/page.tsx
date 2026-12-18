"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, BookOpen, Film, Plus, Sparkles, Trash2 } from "lucide-react";
import { AppShell } from "@/components/layout/AppShell";
import { apiFetch } from "@/lib/api";
import type { Episode, Series, WorkflowMode } from "@/lib/types";

export default function HomePage() {
  const router = useRouter();
  const queryClient = useQueryClient();

  const [showCreate, setShowCreate] = useState(false);
  const [title, setTitle] = useState("");
  const [genre, setGenre] = useState("国漫热血");
  const [stylePreset, setStylePreset] = useState("cel-shaded cinematic anime");
  const [synopsis, setSynopsis] = useState("");
  const [workflowMode, setWorkflowMode] = useState<WorkflowMode>("staged");
  const [openingId, setOpeningId] = useState<string | null>(null);

  const { data: seriesList = [], isLoading } = useQuery({
    queryKey: ["series"],
    queryFn: () => apiFetch<Series[]>("/api/v1/series"),
  });

  const createSeriesMutation = useMutation({
    mutationFn: async () => {
      const series = await apiFetch<Series>("/api/v1/series", {
        method: "POST",
        body: JSON.stringify({
          title,
          genre,
          visual_style_preset: stylePreset,
          synopsis,
          default_workflow_mode: workflowMode,
        }),
      });
      const ep1 = await apiFetch<Episode>(`/api/v1/series/${series.id}/episodes`, {
        method: "POST",
        body: JSON.stringify({
          title: "第 1 集 · 开篇",
          script_content: "暴雨夜，黑衣少年踏入破败古庙，拾起尘封的断剑。\n一道雷电劈落，剑身泛起幽蓝光芒。",
          workflow_mode: workflowMode,
        }),
      });
      return { series, ep1 };
    },
    onSuccess: ({ ep1 }) => {
      queryClient.invalidateQueries({ queryKey: ["series"] });
      setShowCreate(false);
      setTitle("");
      setSynopsis("");
      router.push(`/episodes/${ep1.id}`);
    },
  });

  const deleteSeriesMutation = useMutation({
    mutationFn: (seriesId: string) =>
      apiFetch<void>(`/api/v1/series/${seriesId}`, { method: "DELETE" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["series"] }),
  });

  async function openSeriesWorkbench(series: Series) {
    setOpeningId(series.id);
    try {
      const episodes = await apiFetch<Episode[]>(`/api/v1/series/${series.id}/episodes`);
      if (episodes.length > 0) {
        router.push(`/episodes/${episodes[episodes.length - 1].id}`);
      } else {
        const ep = await apiFetch<Episode>(`/api/v1/series/${series.id}/episodes`, {
          method: "POST",
          body: JSON.stringify({
            title: "第 1 集",
            script_content: "",
            workflow_mode: series.default_workflow_mode,
          }),
        });
        router.push(`/episodes/${ep.id}`);
      }
    } finally {
      setOpeningId(null);
    }
  }

  return (
    <AppShell>
      <div className="mx-auto max-w-6xl px-4 py-8">
        <div className="mb-8 flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-white">漫剧项目工作台</h1>
            <p className="mt-1 text-sm text-slate-400">
              支持一部剧多集连载、跨项目角色/场景/BGM 资产复用，与右侧 AI Agent 副驾驶协同创作。
            </p>
          </div>
          <button
            type="button"
            onClick={() => setShowCreate((v) => !v)}
            className="flex items-center gap-2 rounded-xl bg-indigo-600 px-4 py-2.5 text-sm font-medium text-white shadow-lg shadow-indigo-500/20 transition hover:bg-indigo-500"
          >
            <Plus className="h-4 w-4" />
            新建连载漫剧
          </button>
        </div>

        {showCreate && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              createSeriesMutation.mutate();
            }}
            className="mb-8 rounded-2xl border border-indigo-500/30 bg-[#121826] p-6"
          >
            <div className="mb-4 flex items-center gap-2 text-sm font-semibold text-indigo-300">
              <Sparkles className="h-4 w-4" />
              创建新剧集（将自动初始化第 1 集并进入混合工作台）
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-xs text-slate-400">剧集名称 *</label>
                <input
                  required
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  placeholder="例如：剑鸣九霄"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">题材分类</label>
                <input
                  value={genre}
                  onChange={(e) => setGenre(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">全局画风预设</label>
                <input
                  value={stylePreset}
                  onChange={(e) => setStylePreset(e.target.value)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">默认创作编排模式</label>
                <select
                  value={workflowMode}
                  onChange={(e) => setWorkflowMode(e.target.value as WorkflowMode)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
                >
                  <option value="staged">阶段式批处理（分步挑图可控 · 推荐）</option>
                  <option value="full_auto">全自动一条龙草稿模式</option>
                </select>
              </div>
              <div className="md:col-span-2">
                <label className="mb-1 block text-xs text-slate-400">世界观 / 剧情梗概</label>
                <textarea
                  rows={2}
                  value={synopsis}
                  onChange={(e) => setSynopsis(e.target.value)}
                  placeholder="一句话描述核心主线与角色羁绊..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:border-indigo-500"
                />
              </div>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowCreate(false)}
                className="rounded-lg border border-slate-700 px-4 py-2 text-xs text-slate-300 hover:bg-slate-800"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={createSeriesMutation.isPending}
                className="rounded-lg bg-indigo-600 px-5 py-2 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-60"
              >
                {createSeriesMutation.isPending ? "创建中..." : "创建并进入工作台"}
              </button>
            </div>
          </form>
        )}

        {isLoading ? (
          <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
            {[1, 2, 3].map((k) => (
              <div
                key={k}
                className="h-44 animate-pulse rounded-2xl border border-slate-800 bg-[#121826]"
              />
            ))}
          </div>
        ) : seriesList.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-slate-800 bg-[#121826]/60 py-16 text-center">
            <Film className="mx-auto mb-3 h-10 w-10 text-slate-600" />
            <h2 className="text-base font-medium text-slate-200">还没有漫剧项目</h2>
            <p className="mt-1 text-xs text-slate-400">
              点击右上角「新建连载漫剧」，开启第一部动态有声漫剧创作。
            </p>
          </div>
        ) : (
          <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
            {seriesList.map((series) => (
              <div
                key={series.id}
                className="group flex flex-col justify-between rounded-2xl border border-slate-800 bg-[#121826] p-5 transition hover:border-indigo-500/50"
              >
                <div>
                  <div className="mb-2 flex items-start justify-between gap-2">
                    <h3 className="text-base font-semibold text-white">{series.title}</h3>
                    <button
                      type="button"
                      title="删除剧集"
                      onClick={() => deleteSeriesMutation.mutate(series.id)}
                      className="rounded p-1 text-slate-500 opacity-0 transition hover:bg-rose-500/15 hover:text-rose-400 group-hover:opacity-100"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                  <div className="mb-3 flex flex-wrap gap-1.5 text-[11px]">
                    {series.genre && (
                      <span className="rounded bg-slate-800 px-2 py-0.5 text-slate-300">
                        {series.genre}
                      </span>
                    )}
                    <span className="rounded bg-indigo-500/15 px-2 py-0.5 text-indigo-300">
                      <BookOpen className="mr-1 inline h-3 w-3" />
                      共 {series.episode_count} 集
                    </span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-slate-400">
                      {series.default_workflow_mode === "full_auto" ? "一条龙模式" : "阶段式可控"}
                    </span>
                  </div>
                  <p className="line-clamp-2 text-xs text-slate-400">
                    {series.synopsis || "暂无剧情梗概"}
                  </p>
                </div>

                <div className="mt-5 flex items-center justify-between border-t border-slate-800/80 pt-3">
                  <span className="truncate text-[11px] text-slate-500">
                    画风：{series.visual_style_preset || "默认"}
                  </span>
                  <button
                    type="button"
                    disabled={openingId === series.id}
                    onClick={() => openSeriesWorkbench(series)}
                    className="flex items-center gap-1 rounded-lg bg-slate-800 px-3 py-1.5 text-xs font-medium text-indigo-300 transition hover:bg-indigo-600 hover:text-white"
                  >
                    {openingId === series.id ? "进入中..." : "进入工作台"}
                    <ArrowRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </AppShell>
  );
}
