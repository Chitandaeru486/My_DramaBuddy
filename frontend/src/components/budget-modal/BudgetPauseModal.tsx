"use client";

import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { AlertTriangle, Play, Wallet } from "lucide-react";
import { ApiError, apiFetch } from "@/lib/api";
import type { BatchRun } from "@/lib/types";

interface BudgetPauseModalProps {
  batch: BatchRun;
  executeInline: boolean;
  onClose: () => void;
  onResumed: () => void;
}

const LEVEL_LABELS: Record<string, string> = {
  batch_limit: "单批次 / 单集预算上限",
  daily_limit: "全局每日总预算上限",
  monthly_limit: "全局月度总预算上限",
};

export function BudgetPauseModal({
  batch,
  executeInline,
  onClose,
  onResumed,
}: BudgetPauseModalProps) {
  const detail = batch.pause_detail_json || {};
  const triggerLevel = detail.trigger_level || "batch_limit";
  const suggested = Math.max(0.5, Number(detail.shortfall_usd || 0.5) * 2);
  const [extraAmount, setExtraAmount] = useState(suggested.toFixed(2));
  const [error, setError] = useState<string | null>(null);

  const resumeMutation = useMutation({
    mutationFn: () => {
      const body: Record<string, unknown> = {
        execute_inline: executeInline,
        extra_batch_budget_usd: triggerLevel === "batch_limit" ? extraAmount : "0",
        extra_daily_budget_usd: triggerLevel === "daily_limit" ? extraAmount : "0",
        extra_monthly_budget_usd: triggerLevel === "monthly_limit" ? extraAmount : "0",
      };
      return apiFetch<BatchRun>(`/api/v1/batches/${batch.id}/resume-budget`, {
        method: "POST",
        body: JSON.stringify(body),
      });
    },
    onSuccess: () => {
      setError(null);
      onResumed();
    },
    onError: (err) => {
      setError(err instanceof ApiError ? err.message : "追加额度续跑失败。");
    },
  });

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-sm">
      <div className="w-full max-w-lg rounded-2xl border border-amber-500/50 bg-[#121826] p-6 shadow-2xl">
        <div className="mb-4 flex items-center gap-2.5 text-amber-400">
          <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-500/15 ring-1 ring-amber-500/40">
            <AlertTriangle className="h-5 w-5" />
          </div>
          <div>
            <h3 className="text-base font-semibold text-white">预算已达上限 · 批次已安全挂起</h3>
            <p className="text-xs text-amber-300/90">
              触发级别：{LEVEL_LABELS[triggerLevel] || triggerLevel}
            </p>
          </div>
        </div>

        <p className="rounded-xl border border-slate-800 bg-slate-900/80 p-3 text-xs leading-relaxed text-slate-300">
          {detail.message || "已暂停派发后续未执行镜头，已生成完成的镜头成果已完整落库保留。"}
        </p>

        <div className="mt-4 grid grid-cols-3 gap-2 text-center">
          <div className="rounded-lg bg-slate-900 p-2.5">
            <div className="text-[11px] text-slate-400">已完成并保留</div>
            <div className="mt-0.5 text-lg font-bold text-emerald-400">
              {detail.succeeded_items ?? batch.succeeded_items} 镜
            </div>
          </div>
          <div className="rounded-lg bg-slate-900 p-2.5">
            <div className="text-[11px] text-slate-400">挂起待续跑</div>
            <div className="mt-0.5 text-lg font-bold text-amber-400">
              {detail.paused_items ?? 0} 镜
            </div>
          </div>
          <div className="rounded-lg bg-slate-900 p-2.5">
            <div className="text-[11px] text-slate-400">已花 / 上限</div>
            <div className="mt-0.5 text-sm font-semibold text-white">
              ${Number(detail.current_spent_usd || batch.budget_spent_usd).toFixed(3)} / $
              {Number(detail.limit_usd || batch.budget_limit_usd).toFixed(2)}
            </div>
          </div>
        </div>

        <div className="mt-4">
          <label className="mb-1 flex items-center gap-1.5 text-xs text-slate-300">
            <Wallet className="h-3.5 w-3.5 text-amber-400" />
            本次追加额度（USD，将直接从断点续跑剩余镜头，绝不重算已完成镜头）
          </label>
          <input
            type="number"
            step="0.05"
            min="0.01"
            value={extraAmount}
            onChange={(e) => setExtraAmount(e.target.value)}
            className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-amber-500"
          />
        </div>

        {error && (
          <div className="mt-3 rounded-lg bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
            {error}
          </div>
        )}

        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-700 px-4 py-2 text-xs text-slate-300 hover:bg-slate-800"
          >
            暂不追加（保留进度）
          </button>
          <button
            type="button"
            disabled={resumeMutation.isPending}
            onClick={() => resumeMutation.mutate()}
            className="flex items-center gap-1.5 rounded-lg bg-amber-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-amber-400 disabled:opacity-60"
          >
            <Play className="h-3.5 w-3.5" />
            {resumeMutation.isPending ? "续跑中..." : "追加额度并断点续跑"}
          </button>
        </div>
      </div>
    </div>
  );
}
