import Link from "next/link";

export default function ExperimentsPage() {
  return (
    <main className="max-w-6xl mx-auto px-6 py-10">
      <div className="flex items-center justify-between mb-6">
        <div>
          <h1 className="text-2xl font-bold">Experiments</h1>
          <p className="text-slate-500 text-sm">
            Create and run fault-injection experiments against your agents.
          </p>
        </div>
        <Link
          href="/experiments/new"
          className="px-4 py-2 bg-brand-600 text-white rounded-lg hover:bg-brand-700 text-sm font-medium"
        >
          + New Experiment
        </Link>
      </div>

      <div className="bg-white border rounded-xl p-12 text-center text-slate-500">
        Experiments list loads here once the API is wired up.
      </div>
    </main>
  );
}
