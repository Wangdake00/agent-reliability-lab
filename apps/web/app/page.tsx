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
              Experiments
            </Link>
            <Link href="/suites" className="hover:text-brand-600">
              Suites
            </Link>
            <Link href="/agents" className="hover:text-brand-600">
              Agents
            </Link>
            <Link href="/reports" className="hover:text-brand-600">
              Reports
            </Link>
          </nav>
        </div>
      </header>

      <section className="max-w-6xl mx-auto px-6 py-16 flex-1">
        <h1 className="text-5xl font-bold tracking-tight">
          AI Agent <span className="text-brand-600">Reliability</span> in the Lab
        </h1>
        <p className="mt-6 text-lg text-slate-600 max-w-2xl">
          AgentLab runs controlled fault-injection experiments against LangGraph agents.
          Record responses, replay from checkpoints, and quantify how reliably your agent
          handles model errors, tool failures, and missing context — across versions.
        </p>

        <div className="mt-10 flex gap-4">
          <Link
            href="/experiments"
            className="px-5 py-2.5 bg-brand-600 text-white rounded-lg hover:bg-brand-700 font-medium"
          >
            Open Experiments
          </Link>
          <Link
            href="https://github.com/"
            className="px-5 py-2.5 border rounded-lg hover:bg-white font-medium"
          >
            View on GitHub
          </Link>
        </div>

        <div className="mt-16 grid md:grid-cols-3 gap-6">
          {[
            {
              title: "Fault Injection",
              body: "Model / Tool / Retrieval faults, targetable to node, tool, and call index.",
            },
            {
              title: "Controlled Replay",
              body: "Response recording + LangGraph Checkpoint Replay/Fork for deterministic runs.",
            },
            {
              title: "Version Regression",
              body: "Compare baseline vs. candidate and gate reliability regressions in CI.",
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
          AgentLab © {new Date().getFullYear()} — Phase 0 / MVP in progress
        </div>
      </footer>
    </main>
  );
}
