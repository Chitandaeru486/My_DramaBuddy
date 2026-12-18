"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Clapperboard,
  FolderKanban,
  KeyRound,
  LogOut,
  ReceiptText,
  ShieldAlert,
} from "lucide-react";
import { apiFetch } from "@/lib/api";
import { useAuthStore } from "@/lib/auth-store";
import type { ApprovalRequest } from "@/lib/types";

const NAV_ITEMS = [
  { href: "/", label: "剧集工作台", icon: Clapperboard },
  { href: "/assets", label: "跨项目资产库", icon: FolderKanban },
  { href: "/settings", label: "BYOK 与预算", icon: KeyRound },
  { href: "/ledger", label: "费用与 Trace 账单", icon: ReceiptText },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const { token, user, hydrated, clearAuth } = useAuthStore();

  useEffect(() => {
    if (hydrated && !token) {
      router.replace("/login");
    }
  }, [hydrated, token, router]);

  const { data: pendingApprovals } = useQuery({
    queryKey: ["approvals", "PENDING"],
    queryFn: () => apiFetch<ApprovalRequest[]>("/api/v1/approvals?status=PENDING"),
    enabled: Boolean(token),
    refetchInterval: 15_000,
  });

  if (!hydrated || !token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#0b0f17] text-slate-400">
        正在校验登录状态...
      </div>
    );
  }

  const pendingCount = pendingApprovals?.length ?? 0;

  return (
    <div className="flex min-h-screen flex-col bg-[#0b0f17] text-slate-100">
      <header className="sticky top-0 z-30 border-b border-slate-800/80 bg-[#0d1320]/95 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-[1680px] items-center justify-between px-4">
          <div className="flex items-center gap-6">
            <Link href="/" className="flex items-center gap-2 font-semibold tracking-tight">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-indigo-500/20 text-indigo-400 ring-1 ring-indigo-500/40">
                <Clapperboard className="h-4 w-4" />
              </span>
              <span className="text-sm text-white">DramaBuddy</span>
              <span className="hidden rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-400 sm:inline">
                AI 漫剧工作室
              </span>
            </Link>

            <nav className="flex items-center gap-1">
              {NAV_ITEMS.map((item) => {
                const Icon = item.icon;
                const active =
                  item.href === "/"
                    ? pathname === "/" || pathname.startsWith("/episodes/")
                    : pathname.startsWith(item.href);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                      active
                        ? "bg-indigo-500/15 text-indigo-300 ring-1 ring-indigo-500/30"
                        : "text-slate-400 hover:bg-slate-800/70 hover:text-slate-200"
                    }`}
                  >
                    <Icon className="h-3.5 w-3.5" />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
            </nav>
          </div>

          <div className="flex items-center gap-3">
            {pendingCount > 0 && (
              <span
                title="有待人工审批的高风险动作"
                className="flex items-center gap-1 rounded-full bg-amber-500/15 px-2.5 py-1 text-xs font-medium text-amber-300 ring-1 ring-amber-500/40"
              >
                <ShieldAlert className="h-3.5 w-3.5" />
                待审批 {pendingCount}
              </span>
            )}
            <span className="hidden text-xs text-slate-400 md:inline">
              {user?.username} ({user?.email})
            </span>
            <button
              type="button"
              onClick={() => {
                clearAuth();
                router.replace("/login");
              }}
              className="flex items-center gap-1 rounded-lg border border-slate-700 px-2.5 py-1 text-xs text-slate-300 transition hover:border-slate-500 hover:text-white"
            >
              <LogOut className="h-3.5 w-3.5" />
              退出
            </button>
          </div>
        </div>
      </header>

      <main className="flex-1">{children}</main>
    </div>
  );
}
