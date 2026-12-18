import type { Metadata } from "next";
import { Providers } from "@/components/providers";
import "./globals.css";

export const metadata: Metadata = {
  title: "DramaBuddy · AI 漫剧创作助手",
  description: "动态有声漫剧混合工作台：分镜抽卡、多集连载、Agent 副驾驶、HITL 审批与两级预算护栏",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN" className="dark">
      <body className="min-h-screen bg-[#0b0f17] text-slate-100 antialiased">
        <Providers>{children}</Providers>
      </body>
    </html>
  );
}
