import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AgentLab — AI Agent Reliability Console",
  description:
    "Run fault-injection experiments against LangGraph agents, compare versions, and gate regressions in CI.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body className="bg-slate-50 text-slate-900 antialiased">{children}</body>
    </html>
  );
}
