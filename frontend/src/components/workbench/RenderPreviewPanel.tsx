"use client";

import { Download, Film, Subtitles } from "lucide-react";
import { downloadAuthenticatedFile } from "@/lib/api";
import type { RenderExport } from "@/lib/types";
import { useAuthenticatedMediaUrl } from "@/lib/use-auth-media";

function RenderCard({ render }: { render: RenderExport }) {
  const videoUrl = useAuthenticatedMediaUrl(
    render.storage_key ? `/api/v1/renders/${render.id}/file` : null
  );

  return (
    <div className="rounded-2xl border border-slate-800 bg-[#121826] p-5">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Film className="h-4 w-4 text-indigo-400" />
          <span className="text-sm font-semibold text-white">
            成片 MP4 · {render.duration_sec?.toFixed(1) ?? "?"} 秒
          </span>
          <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-300">
            {render.status}
          </span>
        </div>
        <button
          type="button"
          onClick={() =>
            downloadAuthenticatedFile(
              `/api/v1/renders/${render.id}/file?download=true`,
              `episode_${render.episode_id}.mp4`
            )
          }
          className="flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
        >
          <Download className="h-3.5 w-3.5" />
          下载 MP4 到本地
        </button>
      </div>

      {videoUrl ? (
        <video
          controls
          src={videoUrl}
          className="aspect-video w-full rounded-xl border border-slate-800 bg-black"
        />
      ) : (
        <div className="flex aspect-video items-center justify-center rounded-xl bg-slate-950 text-xs text-slate-500">
          正在加载成片预览...
        </div>
      )}

      <div className="mt-3 flex flex-wrap gap-4 text-xs text-slate-400">
        <span>大小：{((render.file_size_bytes || 0) / 1024).toFixed(1)} KB</span>
        <span>Trace: {render.trace_id}</span>
        <span>SHA256: {render.sha256?.slice(0, 12)}...</span>
      </div>

      {render.manifest_json?.subtitles_srt && (
        <div className="mt-3 rounded-lg border border-slate-800 bg-slate-900/80 p-3">
          <div className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-slate-400">
            <Subtitles className="h-3.5 w-3.5" />
            内嵌字幕 SRT 预览
          </div>
          <pre className="max-h-32 overflow-y-auto whitespace-pre-wrap text-[11px] text-slate-300">
            {render.manifest_json.subtitles_srt}
          </pre>
        </div>
      )}
    </div>
  );
}

export function RenderPreviewPanel({ renders }: { renders: RenderExport[] }) {
  if (renders.length === 0) {
    return (
      <div className="rounded-2xl border border-dashed border-slate-800 py-14 text-center text-sm text-slate-500">
        尚未合成 MP4 成片。先完成分镜生图/配音后，点击顶部「合成 MP4」或「全自动一条龙」。
      </div>
    );
  }
  return (
    <div className="space-y-4">
      {renders.map((r) => (
        <RenderCard key={r.id} render={r} />
      ))}
    </div>
  );
}
