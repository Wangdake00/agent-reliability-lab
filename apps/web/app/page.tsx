import Link from "next/link";

export default function HomePage() {
  return (
    <main className="min-h-screen flex flex-col">
      <header className="border-b bg-white">
        <div className="max-w-6xl mx-auto px-6 py-4 flex items-center justify-between">
          <Link href="/" className="flex items-center gap-2">
            <span className="font-bold text-xl text-brand-700">AgentLab</span>
            <span className="text-xs bg-brand-100 text-brand-700 px-2 py-0.5 rounded-full">
              v0.1
            </span>
          </Link>
          <nav className="flex items-center gap-6 text-sm">
            <Link href="/experiments" className="hover:text-brand-600">
              实验
            </Link>
            <Link href="/suites" className="hover:text-brand-600">
              测试集
            </Link>
            <Link href="/agents" className="hover:text-brand-600">
              智能体
            </Link>
            <Link href="/reports" className="hover:text-brand-600">
              报告
            </Link>
          </nav>
        </div>
      </header>

      <section className="max-w-6xl mx-auto px-6 py-16 flex-1">
        <h1 className="text-5xl font-bold tracking-tight">
          智能体<span className="text-brand-600">可靠性</span>实验平台
        </h1>
        <p className="mt-6 text-lg text-slate-600 max-w-2xl">
          AgentLab 为 LangGraph 智能体运行可控的故障注入实验。记录响应、从检查点重放，
          并量化智能体在不同版本中应对模型错误、工具故障和上下文缺失的可靠性。
        </p>

        <div className="mt-10 flex gap-4">
          <Link
            href="/experiments"
            className="px-5 py-2.5 bg-brand-600 text-white rounded-lg hover:bg-brand-700 font-medium"
          >
            进入实验
          </Link>
          <Link
            href="https://github.com/"
            className="px-5 py-2.5 border rounded-lg hover:bg-white font-medium"
          >
            访问 GitHub
          </Link>
        </div>

        <div className="mt-16 grid md:grid-cols-3 gap-6">
          {[
            {
              title: "故障注入",
              body: "支持模型、工具和检索故障，可精确指定节点、工具与调用序号。",
            },
            {
              title: "可控重放",
              body: "通过响应录制与 LangGraph 检查点重放、分叉，实现确定性运行。",
            },
            {
              title: "版本回归",
              body: "对比基线与候选版本，在持续集成中拦截可靠性回归。",
            },
          ].map((f) => (
            <div
              key={f.title}
              className="p-6 bg-white rounded-xl border hover:border-brand-500 transition-colors"
            >
              <h3 className="font-semibold text-lg">{f.title}</h3>
              <p className="mt-2 text-sm text-slate-600">{f.body}</p>
            </div>
          ))}
        </div>
      </section>

      <footer className="border-t bg-white">
        <div className="max-w-6xl mx-auto px-6 py-6 text-sm text-slate-500">
          AgentLab © {new Date().getFullYear()} — 智能体可靠性实验平台
        </div>
      </footer>
    </main>
  );
}
