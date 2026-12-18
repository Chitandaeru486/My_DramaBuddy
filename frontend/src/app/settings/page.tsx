"use client";

import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  KeyRound,
  PlugZap,
  Plus,
  Save,
  ShieldCheck,
  Trash2,
  Wallet,
  XCircle,
} from "lucide-react";
import { AppShell } from "@/components/layout/AppShell";
import { ApiError, apiFetch } from "@/lib/api";
import type {
  BudgetPolicy,
  CapabilityType,
  CredentialTestResponse,
  ModelCredential,
  ProviderType,
} from "@/lib/types";

export default function SettingsPage() {
  const queryClient = useQueryClient();

  const [name, setName] = useState("");
  const [provider, setProvider] = useState<ProviderType>("mock");
  const [capability, setCapability] = useState<CapabilityType>("text");
  const [modelName, setModelName] = useState("mock-gpt-4o");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [isDefault, setIsDefault] = useState(true);
  const [credBanner, setCredBanner] = useState<string | null>(null);
  const [testingId, setTestingId] = useState<string | null>(null);

  const [batchLimit, setBatchLimit] = useState("5.00");
  const [dailyLimit, setDailyLimit] = useState("20.00");
  const [monthlyLimit, setMonthlyLimit] = useState("200.00");
  const [budgetSavedMsg, setBudgetSavedMsg] = useState<string | null>(null);

  const { data: credentials = [] } = useQuery({
    queryKey: ["credentials"],
    queryFn: () => apiFetch<ModelCredential[]>("/api/v1/credentials"),
  });

  const { data: budgetPolicy } = useQuery({
    queryKey: ["budget-policy"],
    queryFn: () => apiFetch<BudgetPolicy>("/api/v1/budget-policy"),
  });

  useEffect(() => {
    if (budgetPolicy) {
      setBatchLimit(Number(budgetPolicy.default_batch_limit_usd).toFixed(2));
      setDailyLimit(Number(budgetPolicy.daily_limit_usd).toFixed(2));
      setMonthlyLimit(Number(budgetPolicy.monthly_limit_usd).toFixed(2));
    }
  }, [budgetPolicy]);

  const createCredMutation = useMutation({
    mutationFn: () =>
      apiFetch<ModelCredential>("/api/v1/credentials", {
        method: "POST",
        body: JSON.stringify({
          name,
          provider,
          capability,
          model_name: modelName,
          base_url: baseUrl.trim() || null,
          api_key: apiKey,
          is_default: isDefault,
        }),
      }),
    onSuccess: (created) => {
      setCredBanner(`已加密保存凭证《${created.name}》（掩码 ${created.key_mask}）。`);
      setName("");
      setApiKey("");
      queryClient.invalidateQueries({ queryKey: ["credentials"] });
    },
    onError: (err) => setCredBanner(err instanceof ApiError ? err.message : "保存失败"),
  });

  const deleteCredMutation = useMutation({
    mutationFn: (id: string) => apiFetch<void>(`/api/v1/credentials/${id}`, { method: "DELETE" }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["credentials"] }),
  });

  async function handleTestConnectivity(credId: string) {
    setTestingId(credId);
    setCredBanner(null);
    try {
      const res = await apiFetch<CredentialTestResponse>(`/api/v1/credentials/${credId}/test`, {
        method: "POST",
      });
      setCredBanner(
        res.ok
          ? `连通性测试通过（${res.latency_ms}ms）：${res.message}`
          : `连通性测试失败 [${res.error_code}]：${res.message}`
      );
      queryClient.invalidateQueries({ queryKey: ["credentials"] });
    } catch (err) {
      setCredBanner(err instanceof ApiError ? err.message : "测试失败");
    } finally {
      setTestingId(null);
    }
  }

  const updateBudgetMutation = useMutation({
    mutationFn: () =>
      apiFetch<BudgetPolicy>("/api/v1/budget-policy", {
        method: "PUT",
        body: JSON.stringify({
          default_batch_limit_usd: batchLimit,
          daily_limit_usd: dailyLimit,
          monthly_limit_usd: monthlyLimit,
          currency: "USD",
        }),
      }),
    onSuccess: () => {
      setBudgetSavedMsg("两级预算上限已更新，超限时将自动挂起批次等待你追加额度确认。");
      queryClient.invalidateQueries({ queryKey: ["budget-policy"] });
    },
    onError: (err) => setBudgetSavedMsg(err instanceof ApiError ? err.message : "更新失败"),
  });

  return (
    <AppShell>
      <div className="mx-auto max-w-6xl space-y-8 px-4 py-8">
        {/* Section 1: BYOK Model Credentials */}
        <section>
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h1 className="flex items-center gap-2 text-2xl font-bold text-white">
                <KeyRound className="h-6 w-6 text-indigo-400" />
                BYOK 模型密钥中心
              </h1>
              <p className="mt-1 text-xs text-slate-400">
                所有 API Key 均经 AES-256-GCM + 用户 AAD 绑定加密落库，界面仅展示掩码、日志自动脱敏；调用失败严禁私自切模型。
              </p>
            </div>
            <span className="hidden items-center gap-1 rounded-full bg-emerald-500/10 px-3 py-1 text-xs text-emerald-300 ring-1 ring-emerald-500/30 md:flex">
              <ShieldCheck className="h-3.5 w-3.5" /> AES-256-GCM 密文落库
            </span>
          </div>

          {credBanner && (
            <div className="mb-4 rounded-xl border border-indigo-500/30 bg-indigo-500/10 px-4 py-2.5 text-xs text-indigo-200">
              {credBanner}
            </div>
          )}

          <form
            onSubmit={(e) => {
              e.preventDefault();
              createCredMutation.mutate();
            }}
            className="mb-6 rounded-2xl border border-slate-800 bg-[#121826] p-5"
          >
            <div className="mb-3 flex items-center gap-1.5 text-sm font-semibold text-white">
              <Plus className="h-4 w-4 text-indigo-400" />
              添加新模型凭证
            </div>
            <div className="grid gap-3 md:grid-cols-3">
              <div>
                <label className="mb-1 block text-xs text-slate-400">凭证名称 *</label>
                <input
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="如：我的 OpenAI 文本 Key"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">厂商协议</label>
                <select
                  value={provider}
                  onChange={(e) => setProvider(e.target.value as ProviderType)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
                >
                  <option value="mock">Mock 本地可控适配器（零费用联调）</option>
                  <option value="openai_compat">OpenAI 兼容协议（DeepSeek / OpenAI / 中转）</option>
                  <option value="gemini">Gemini</option>
                  <option value="kling">可灵 Kling (I2V)</option>
                  <option value="fish_audio">FishAudio (TTS)</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">能力类型</label>
                <select
                  value={capability}
                  onChange={(e) => setCapability(e.target.value as CapabilityType)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
                >
                  <option value="text">文本 LLM（剧本/分镜/Agent）</option>
                  <option value="image">图像生成（Image）</option>
                  <option value="video">图生视频（I2V）</option>
                  <option value="tts">角色配音（TTS）</option>
                  <option value="music">AI BGM 配乐</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">模型名称 *</label>
                <input
                  required
                  value={modelName}
                  onChange={(e) => setModelName(e.target.value)}
                  placeholder="gpt-4o-mini / mock-flux-1"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">Base URL（兼容端点可选）</label>
                <input
                  value={baseUrl}
                  onChange={(e) => setBaseUrl(e.target.value)}
                  placeholder="https://api.openai.com/v1"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">API Key（提交即加密）*</label>
                <input
                  type="password"
                  required
                  minLength={4}
                  value={apiKey}
                  onChange={(e) => setApiKey(e.target.value)}
                  placeholder="sk-..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs text-white"
                />
              </div>
            </div>
            <div className="mt-4 flex items-center justify-between">
              <label className="flex items-center gap-2 text-xs text-slate-300">
                <input
                  type="checkbox"
                  checked={isDefault}
                  onChange={(e) => setIsDefault(e.target.checked)}
                  className="accent-indigo-500"
                />
                设为该能力的默认凭证
              </label>
              <button
                type="submit"
                disabled={createCredMutation.isPending}
                className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-medium text-white hover:bg-indigo-500"
              >
                {createCredMutation.isPending ? "加密保存中..." : "加密保存凭证"}
              </button>
            </div>
          </form>

          <div className="space-y-3">
            {credentials.length === 0 ? (
              <div className="rounded-2xl border border-dashed border-slate-800 py-10 text-center text-xs text-slate-500">
                暂未配置自定义 BYOK 凭证（未配置时本地开发默认使用内置 Mock 适配器）。
              </div>
            ) : (
              credentials.map((c) => (
                <div
                  key={c.id}
                  className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-800 bg-[#121826] p-4"
                >
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-white">{c.name}</span>
                      <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] uppercase text-indigo-300">
                        {c.capability}
                      </span>
                      <span className="rounded bg-slate-900 px-2 py-0.5 text-[10px] text-slate-300">
                        {c.provider} / {c.model_name}
                      </span>
                      {c.is_default && (
                        <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-300">
                          默认
                        </span>
                      )}
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-3 text-xs text-slate-400">
                      <span>
                        密钥掩码：<code className="text-slate-200">{c.key_mask}</code>
                      </span>
                      {c.last_test_status === "ok" && (
                        <span className="flex items-center gap-1 text-emerald-400">
                          <CheckCircle2 className="h-3.5 w-3.5" />
                          连通正常（{c.last_test_latency_ms}ms）
                        </span>
                      )}
                      {c.last_test_status === "failed" && (
                        <span className="flex items-center gap-1 text-rose-400">
                          <XCircle className="h-3.5 w-3.5" />
                          上次测试失败：{c.last_test_message}
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={testingId === c.id}
                      onClick={() => handleTestConnectivity(c.id)}
                      className="flex items-center gap-1.5 rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-3 py-1.5 text-xs font-medium text-indigo-300 hover:bg-indigo-600 hover:text-white"
                    >
                      <PlugZap className="h-3.5 w-3.5" />
                      {testingId === c.id ? "探测中..." : "测试连通性"}
                    </button>
                    <button
                      type="button"
                      onClick={() => deleteCredMutation.mutate(c.id)}
                      className="rounded-lg p-1.5 text-slate-400 hover:bg-rose-500/15 hover:text-rose-400"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        </section>

        {/* Section 2: Two-Tier Budget Policy */}
        <section className="rounded-2xl border border-slate-800 bg-[#121826] p-6">
          <div className="mb-4 flex items-center gap-2">
            <Wallet className="h-5 w-5 text-amber-400" />
            <div>
              <h2 className="text-lg font-semibold text-white">两级预算防烧钱护栏</h2>
              <p className="text-xs text-slate-400">
                触及任意一级上限时自动挂起未执行镜头并弹窗询问追加额度，已完成的镜头成果绝不丢失。
              </p>
            </div>
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              updateBudgetMutation.mutate();
            }}
            className="grid gap-4 md:grid-cols-3"
          >
            <div>
              <label className="mb-1 block text-xs text-slate-400">
                第一级：单批次 / 单集默认上限（USD）
              </label>
              <input
                type="number"
                step="0.01"
                min="0.01"
                value={batchLimit}
                onChange={(e) => setBatchLimit(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">
                第二级：全局每日总上限（USD）
              </label>
              <input
                type="number"
                step="0.01"
                min="0.01"
                value={dailyLimit}
                onChange={(e) => setDailyLimit(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs text-slate-400">
                第二级：全局月度总上限（USD）
              </label>
              <input
                type="number"
                step="0.01"
                min="0.01"
                value={monthlyLimit}
                onChange={(e) => setMonthlyLimit(e.target.value)}
                className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
              />
            </div>

            <div className="flex items-center justify-between md:col-span-3">
              <span className="text-xs text-emerald-300">{budgetSavedMsg || ""}</span>
              <button
                type="submit"
                disabled={updateBudgetMutation.isPending}
                className="flex items-center gap-1.5 rounded-lg bg-amber-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-amber-400"
              >
                <Save className="h-3.5 w-3.5" />
                保存两级预算上限
              </button>
            </div>
          </form>
        </section>
      </div>
    </AppShell>
  );
}
