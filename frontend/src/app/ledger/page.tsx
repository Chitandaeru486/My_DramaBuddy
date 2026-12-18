"use client";

import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Activity, Clock, DollarSign, ReceiptText, Search } from "lucide-react";
import { AppShell } from "@/components/layout/AppShell";
import { apiFetch } from "@/lib/api";
import type { UsageLedgerListResponse } from "@/lib/types";

export default function LedgerPage() {
  const [traceFilter, setTraceFilter] = useState("");
  const [capabilityFilter, setCapabilityFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const { data, isLoading } = useQuery({
    queryKey: ["usage-ledger", traceFilter, capabilityFilter, statusFilter],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (traceFilter.trim()) qs.set("trace_id", traceFilter.trim());
      if (capabilityFilter) qs.set("capability", capabilityFilter);
      if (statusFilter) qs.set("status", statusFilter);
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      return apiFetch<UsageLedgerListResponse>(`/api/v1/ledger${suffix}`);
    },
  });

  const items = data?.items ?? [];

  return (
    <AppShell>
      <div className="mx-auto max-w-6xl px-4 py-8">
        <div className="mb-6">
          <h1 className="flex items-center gap-2 text-2xl font-bold text-white">
            <ReceiptText className="h-6 w-6 text-indigo-400" />
            费用与全链路 Trace 账单
          </h1>
          <p className="mt-1 text-xs text-slate-400">
            每一笔手动调用、Agent 工具调用、异步 Worker 生成与密钥连通测试均带统一 trace_id 留档，支持点击 trace_id 一键反查整条链路。
          </p>
        </div>

        {/* Summary KPI Cards */}
        <div className="mb-6 grid gap-4 sm:grid-cols-3">
          <div className="rounded-2xl border border-slate-800 bg-[#121826] p-4">
            <div className="flex items-center gap-1.5 text-xs text-slate-400">
              <Activity className="h-4 w-4 text-indigo-400" /> 累计调用次数
            </div>
            <div className="mt-2 text-2xl font-bold text-white">{data?.total_calls ?? 0}</div>
          </div>
          <div className="rounded-2xl border border-slate-800 bg-[#121826] p-4">
            <div className="flex items-center gap-1.5 text-xs text-slate-400">
              <DollarSign className="h-4 w-4 text-emerald-400" /> 累计估算费用（USD）
            </div>
            <div className="mt-2 text-2xl font-bold text-emerald-400">
              ${Number(data?.total_estimated_cost_usd ?? 0).toFixed(4)}
            </div>
          </div>
          <div className="rounded-2xl border border-slate-800 bg-[#121826] p-4">
            <div className="flex items-center gap-1.5 text-xs text-slate-400">
              <Clock className="h-4 w-4 text-amber-400" /> 平均单次耗时
            </div>
            <div className="mt-2 text-2xl font-bold text-white">
              {data?.avg_latency_ms ?? 0} <span className="text-xs font-normal text-slate-400">ms</span>
            </div>
          </div>
        </div>

        {/* Filters */}
        <div className="mb-4 flex flex-wrap items-center gap-3">
          <div className="relative flex-1 min-w-[220px]">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
            <input
              value={traceFilter}
              onChange={(e) => setTraceFilter(e.target.value)}
              placeholder="按 trace_id 精确反查..."
              className="w-full rounded-lg border border-slate-800 bg-[#121826] py-2 pl-8 pr-3 text-xs text-white outline-none focus:border-indigo-500"
            />
          </div>
          <select
            value={capabilityFilter}
            onChange={(e) => setCapabilityFilter(e.target.value)}
            className="rounded-lg border border-slate-800 bg-[#121826] px-3 py-2 text-xs text-slate-200"
          >
            <option value="">全部能力</option>
            <option value="text">文本 text</option>
            <option value="image">生图 image</option>
            <option value="video">视频 video</option>
            <option value="tts">配音 tts</option>
            <option value="music">BGM music</option>
            <option value="render">FFmpeg 合成 render</option>
          </select>
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="rounded-lg border border-slate-800 bg-[#121826] px-3 py-2 text-xs text-slate-200"
          >
            <option value="">全部状态</option>
            <option value="succeeded">succeeded</option>
            <option value="failed">failed</option>
          </select>
        </div>

        {/* Audit Table */}
        <div className="overflow-x-auto rounded-2xl border border-slate-800 bg-[#121826]">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-slate-800 bg-slate-900/70 text-[11px] text-slate-400">
              <tr>
                <th className="px-4 py-3">Trace ID</th>
                <th className="px-4 py-3">触发来源</th>
                <th className="px-4 py-3">厂商 / 模型</th>
                <th className="px-4 py-3">能力</th>
                <th className="px-4 py-3">耗时</th>
                <th className="px-4 py-3">估算费用</th>
                <th className="px-4 py-3">状态 / 错误码</th>
                <th className="px-4 py-3">时间</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/70">
              {isLoading ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-500">
                    加载账单中...
                  </td>
                </tr>
              ) : items.length === 0 ? (
                <tr>
                  <td colSpan={8} className="px-4 py-8 text-center text-slate-500">
                    暂无调用记录。
                  </td>
                </tr>
              ) : (
                items.map((row) => (
                  <tr key={row.id} className="hover:bg-slate-900/40">
                    <td className="px-4 py-2.5">
                      <button
                        type="button"
                        onClick={() => setTraceFilter(row.trace_id)}
                        className="font-mono text-[11px] text-indigo-300 hover:underline"
                      >
                        {row.trace_id}
                      </button>
                    </td>
                    <td className="px-4 py-2.5 text-slate-300">{row.trigger_source}</td>
                    <td className="px-4 py-2.5 text-slate-200">
                      {row.provider} / {row.model_name}
                    </td>
                    <td className="px-4 py-2.5">
                      <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] uppercase text-slate-300">
                        {row.capability}
                      </span>
                    </td>
                    <td className="px-4 py-2.5 text-slate-300">{row.latency_ms} ms</td>
                    <td className="px-4 py-2.5 font-medium text-emerald-300">
                      ${Number(row.estimated_cost_usd).toFixed(4)}
                    </td>
                    <td className="px-4 py-2.5">
                      <span
                        className={`rounded px-2 py-0.5 text-[10px] font-medium ${
                          row.status === "succeeded"
                            ? "bg-emerald-500/15 text-emerald-300"
                            : "bg-rose-500/15 text-rose-300"
                        }`}
                      >
                        {row.status}
                        {row.error_code ? ` (${row.error_code})` : ""}
                      </span>
                    </td>
                    <td className="px-4 py-2.5 text-slate-500">
                      {new Date(row.created_at).toLocaleString()}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </AppShell>
  );
}
