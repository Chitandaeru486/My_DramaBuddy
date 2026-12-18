"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Download,
  Image as ImageIcon,
  Music,
  Plus,
  Search,
  Trash2,
  Upload,
  UserCircle2,
} from "lucide-react";
import { AppShell } from "@/components/layout/AppShell";
import { ApiError, apiFetch, downloadAuthenticatedFile } from "@/lib/api";
import type { Asset, AssetType } from "@/lib/types";
import { useAuthenticatedMediaUrl } from "@/lib/use-auth-media";

const ASSET_TYPES: Array<{ value: AssetType | "all"; label: string }> = [
  { value: "all", label: "全部资产" },
  { value: "character", label: "角色定妆/音色" },
  { value: "scene", label: "场景参考" },
  { value: "style", label: "画风预设" },
  { value: "bgm", label: "BGM 配乐" },
  { value: "sfx", label: "音效 SFX" },
];

function AssetMediaPreview({ asset }: { asset: Asset }) {
  const mediaUrl = useAuthenticatedMediaUrl(
    asset.primary_storage_key ? `/api/v1/assets/${asset.id}/file` : null
  );
  if (!asset.primary_storage_key) {
    return (
      <div className="flex h-24 items-center justify-center rounded-lg bg-slate-900/90 text-xs text-slate-500">
        {asset.asset_type === "character" ? (
          <UserCircle2 className="h-8 w-8 text-slate-700" />
        ) : (
          <ImageIcon className="h-7 w-7 text-slate-700" />
        )}
      </div>
    );
  }
  if (!mediaUrl) {
    return (
      <div className="flex h-24 items-center justify-center rounded-lg bg-slate-900 text-xs text-slate-500">
        加载预览中...
      </div>
    );
  }
  if (asset.mime_type?.startsWith("audio/")) {
    return (
      <div className="flex h-24 flex-col justify-center rounded-lg bg-slate-900/90 px-3">
        <div className="mb-1.5 flex items-center gap-1.5 text-[11px] text-indigo-300">
          <Music className="h-3.5 w-3.5" />
          音频预览（Range 流式）
        </div>
        <audio controls src={mediaUrl} className="h-8 w-full" />
      </div>
    );
  }
  return (
    <img
      src={mediaUrl}
      alt={asset.name}
      className="h-24 w-full rounded-lg object-cover ring-1 ring-slate-800"
    />
  );
}

export default function AssetsPage() {
  const queryClient = useQueryClient();
  const [filterType, setFilterType] = useState<AssetType | "all">("all");
  const [search, setSearch] = useState("");
  const [showForm, setShowForm] = useState(false);

  const [assetType, setAssetType] = useState<AssetType>("character");
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [promptTags, setPromptTags] = useState("");
  const [voiceId, setVoiceId] = useState("");
  const [file, setFile] = useState<File | null>(null);

  const [confirmDelete, setConfirmDelete] = useState<{
    asset: Asset;
    referenceCount: number;
    message: string;
  } | null>(null);

  const { data: assets = [], isLoading } = useQuery({
    queryKey: ["assets", filterType, search],
    queryFn: () => {
      const qs = new URLSearchParams();
      if (filterType !== "all") qs.set("asset_type", filterType);
      if (search.trim()) qs.set("q", search.trim());
      const suffix = qs.toString() ? `?${qs.toString()}` : "";
      return apiFetch<Asset[]>(`/api/v1/assets${suffix}`);
    },
  });

  const createMutation = useMutation({
    mutationFn: async () => {
      if (file) {
        const fd = new FormData();
        fd.append("asset_type", assetType);
        fd.append("name", name);
        fd.append("description", description);
        fd.append("prompt_tags", promptTags);
        if (voiceId.trim()) fd.append("voice_id", voiceId.trim());
        fd.append("file", file);
        return apiFetch<Asset>("/api/v1/assets/upload", { method: "POST", body: fd });
      }
      return apiFetch<Asset>("/api/v1/assets", {
        method: "POST",
        body: JSON.stringify({
          asset_type: assetType,
          name,
          description,
          prompt_tags: promptTags,
          voice_id: voiceId.trim() || null,
        }),
      });
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["assets"] });
      setShowForm(false);
      setName("");
      setDescription("");
      setPromptTags("");
      setVoiceId("");
      setFile(null);
    },
  });

  async function handleDelete(asset: Asset, force = false) {
    try {
      await apiFetch<void>(`/api/v1/assets/${asset.id}${force ? "?force=true" : ""}`, {
        method: "DELETE",
      });
      setConfirmDelete(null);
      queryClient.invalidateQueries({ queryKey: ["assets"] });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        const detail = (err.detail || {}) as Record<string, unknown>;
        setConfirmDelete({
          asset,
          referenceCount: Number(detail.reference_count || asset.reference_count || 1),
          message: String(detail.message || "该跨项目资产正被剧集引用，确认强制删除吗？"),
        });
      }
    }
  }

  return (
    <AppShell>
      <div className="mx-auto max-w-6xl px-4 py-8">
        <div className="mb-6 flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-2xl font-bold text-white">跨项目复用资产库</h1>
            <p className="mt-1 text-sm text-slate-400">
              管理跨剧/跨集复用的角色三视图与音色、场景图、画风预设及自上传/AI 生成 BGM，删除受引用保护。
            </p>
          </div>
          <button
            type="button"
            onClick={() => setShowForm((v) => !v)}
            className="flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500"
          >
            <Plus className="h-4 w-4" />
            新增 / 上传资产
          </button>
        </div>

        {showForm && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              createMutation.mutate();
            }}
            className="mb-6 rounded-2xl border border-indigo-500/30 bg-[#121826] p-5"
          >
            <div className="grid gap-4 md:grid-cols-3">
              <div>
                <label className="mb-1 block text-xs text-slate-400">资产类型</label>
                <select
                  value={assetType}
                  onChange={(e) => setAssetType(e.target.value as AssetType)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
                >
                  <option value="character">角色定妆 / 音色</option>
                  <option value="scene">场景参考图</option>
                  <option value="style">画风预设</option>
                  <option value="bgm">BGM 配乐</option>
                  <option value="sfx">音效 SFX</option>
                </select>
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">资产名称 *</label>
                <input
                  required
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="如：林渊（主角）或 热血打斗BGM"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">专属音色 ID（角色可选）</label>
                <input
                  value={voiceId}
                  onChange={(e) => setVoiceId(e.target.value)}
                  placeholder="voice_young_hero_01"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
                />
              </div>
              <div className="md:col-span-2">
                <label className="mb-1 block text-xs text-slate-400">特征提示词 Tags</label>
                <input
                  value={promptTags}
                  onChange={(e) => setPromptTags(e.target.value)}
                  placeholder="black hanfu, scar on left eyebrow, sharp eyes"
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
                />
              </div>
              <div>
                <label className="mb-1 block text-xs text-slate-400">
                  <Upload className="mr-1 inline h-3.5 w-3.5" />
                  本地文件（图/MP3/WAV 可选）
                </label>
                <input
                  type="file"
                  onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-slate-300"
                />
              </div>
              <div className="md:col-span-3">
                <label className="mb-1 block text-xs text-slate-400">详细描述</label>
                <input
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="性格、服装细节或配乐适用情绪..."
                  className="w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white"
                />
              </div>
            </div>
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setShowForm(false)}
                className="rounded-lg border border-slate-700 px-4 py-1.5 text-xs text-slate-300"
              >
                取消
              </button>
              <button
                type="submit"
                disabled={createMutation.isPending}
                className="rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
              >
                {createMutation.isPending ? "保存中..." : "保存到资产库"}
              </button>
            </div>
          </form>
        )}

        <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap gap-1.5">
            {ASSET_TYPES.map((t) => (
              <button
                key={t.value}
                type="button"
                onClick={() => setFilterType(t.value)}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                  filterType === t.value
                    ? "bg-indigo-600 text-white"
                    : "bg-slate-900 text-slate-400 hover:text-white"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
          <div className="relative w-64">
            <Search className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-slate-500" />
            <input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索资产名称或描述..."
              className="w-full rounded-lg border border-slate-800 bg-[#121826] py-1.5 pl-8 pr-3 text-xs text-white outline-none focus:border-indigo-500"
            />
          </div>
        </div>

        {isLoading ? (
          <div className="text-sm text-slate-500">加载资产库中...</div>
        ) : assets.length === 0 ? (
          <div className="rounded-2xl border border-dashed border-slate-800 py-14 text-center text-sm text-slate-500">
            暂无符合条件的资产。
          </div>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {assets.map((asset) => (
              <div
                key={asset.id}
                className="flex flex-col justify-between rounded-2xl border border-slate-800 bg-[#121826] p-4"
              >
                <div>
                  <AssetMediaPreview asset={asset} />
                  <div className="mt-3 flex items-center justify-between gap-2">
                    <h3 className="truncate text-sm font-semibold text-white">{asset.name}</h3>
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-[10px] uppercase text-slate-300">
                      {asset.asset_type}
                    </span>
                  </div>
                  <p className="mt-1 line-clamp-2 text-xs text-slate-400">
                    {asset.description || asset.prompt_tags || "暂无描述"}
                  </p>
                </div>

                <div className="mt-4 flex items-center justify-between border-t border-slate-800/80 pt-3 text-[11px]">
                  <div className="flex items-center gap-2">
                    <span className="rounded bg-indigo-500/15 px-2 py-0.5 text-indigo-300">
                      引用 {asset.reference_count} 处
                    </span>
                    <span className="text-slate-500">
                      {asset.source === "ai_generated" ? "AI 生成" : "用户上传"}
                    </span>
                  </div>
                  <div className="flex items-center gap-1">
                    {asset.primary_storage_key && (
                      <button
                        type="button"
                        title="下载文件"
                        onClick={() =>
                          downloadAuthenticatedFile(
                            `/api/v1/assets/${asset.id}/file?download=true`,
                            asset.name
                          )
                        }
                        className="rounded p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
                      >
                        <Download className="h-3.5 w-3.5" />
                      </button>
                    )}
                    <button
                      type="button"
                      title="删除资产"
                      onClick={() => handleDelete(asset, false)}
                      className="rounded p-1.5 text-slate-400 hover:bg-rose-500/15 hover:text-rose-400"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}

        {confirmDelete && (
          <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm">
            <div className="w-full max-w-md rounded-2xl border border-amber-500/40 bg-[#121826] p-6">
              <div className="mb-3 flex items-center gap-2 text-amber-400">
                <AlertTriangle className="h-5 w-5" />
                <h3 className="text-base font-semibold">破坏性删除二次确认</h3>
              </div>
              <p className="text-sm text-slate-300">{confirmDelete.message}</p>
              <p className="mt-2 text-xs text-slate-400">
                资产《{confirmDelete.asset.name}》当前被引用{" "}
                <strong className="text-amber-300">{confirmDelete.referenceCount}</strong>{" "}
                处，强制删除将解绑这些关联。
              </p>
              <div className="mt-5 flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setConfirmDelete(null)}
                  className="rounded-lg border border-slate-700 px-4 py-2 text-xs text-slate-300"
                >
                  取消
                </button>
                <button
                  type="button"
                  onClick={() => handleDelete(confirmDelete.asset, true)}
                  className="rounded-lg bg-rose-600 px-4 py-2 text-xs font-medium text-white hover:bg-rose-500"
                >
                  确认强制删除
                </button>
              </div>
            </div>
          </div>
        )}
      </div>
    </AppShell>
  );
}
