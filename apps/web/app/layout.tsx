import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AgentLab — 智能体可靠性实验平台",
  description: "面向 LangGraph 智能体开展故障注入实验、版本对比与持续集成回归门禁。",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="zh-CN">
      <body className="bg-slate-50 text-slate-900 antialiased">{children}</body>
    </html>
  );
}
