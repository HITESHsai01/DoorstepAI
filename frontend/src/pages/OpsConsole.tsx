import { useCallback, useEffect, useRef, useState } from 'react';
import { api, clearOpsKey, setOpsKey } from '../api';

interface Props {
  onSelectAwb: (awb: string) => void;
}

const BADGE_COLORS: Record<string, string> = {
  RESOLVED: 'bg-emerald-100 text-emerald-800',
  OUTREACH_SENT: 'bg-blue-100 text-blue-800',
  COLLECTING: 'bg-indigo-100 text-indigo-800',
  AWAITING_CONFIRMATION: 'bg-amber-100 text-amber-800',
  HUMAN_TAKEOVER: 'bg-purple-100 text-purple-800',
  ESCALATED_HUMAN: 'bg-rose-100 text-rose-800',
  OPTED_OUT: 'bg-slate-200 text-slate-700',
  CLOSED_POLITELY: 'bg-slate-200 text-slate-700',
};

export default function OpsConsole({ onSelectAwb }: Props) {
  const [kpis, setKpis] = useState<any>(null);
  const [items, setItems] = useState<any[]>([]);
  const [reasonFilter, setReasonFilter] = useState('');
  const [error, setError] = useState('');
  const [authRequired, setAuthRequired] = useState(false);
  const [opsKeyInput, setOpsKeyInput] = useState('');
  const requestIdRef = useRef(0);

  const load = useCallback(async () => {
    const requestId = ++requestIdRef.current;
    try {
      const [k, s] = await Promise.all([
        api.getKpis(),
        api.listShipments({ reason_code: reasonFilter || undefined }),
      ]);
      if (requestId !== requestIdRef.current) return;
      setKpis(k);
      setItems(s.items);
      setAuthRequired(false);
      setError('');
    } catch (e: any) {
      if (requestId !== requestIdRef.current) return;
      if (e?.status === 401) {
        clearOpsKey();
        setAuthRequired(true);
      }
      setError(e.message || 'Failed to reach backend');
    }
  }, [reasonFilter]);

  useEffect(() => {
    let cancelled = false;
    let timerId: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      try {
        await load();
      } finally {
        if (!cancelled) {
          timerId = setTimeout(poll, 4000);
        }
      }
    };

    poll();
    return () => {
      cancelled = true;
      requestIdRef.current += 1;
      if (timerId !== undefined) clearTimeout(timerId);
    };
  }, [load]);

  const handleSaveOpsKey = (e: React.FormEvent) => {
    e.preventDefault();
    setOpsKey(opsKeyInput);
    setOpsKeyInput('');
    setAuthRequired(false);
    setError('');
    load();
  };

  return (
    <div className="space-y-6">
      {authRequired && (
        <form
          onSubmit={handleSaveOpsKey}
          className="rounded-xl bg-amber-50 border border-amber-200 p-4 flex flex-wrap items-center gap-3"
        >
          <span className="text-sm font-semibold text-amber-900">Ops API Key Required</span>
          <input
            type="password"
            value={opsKeyInput}
            onChange={(e) => setOpsKeyInput(e.target.value)}
            placeholder="Enter X-Ops-Key..."
            className="flex-1 min-w-[200px] border border-amber-300 bg-white rounded-lg px-3 py-1.5 text-sm"
          />
          <button
            type="submit"
            className="px-4 py-1.5 rounded-lg bg-slate-900 text-white text-sm font-medium hover:bg-slate-700"
          >
            Save
          </button>
        </form>
      )}

      {error && !authRequired && (
        <div className="rounded-lg bg-rose-50 border border-rose-200 p-3 text-sm text-rose-700">
          Backend error: {error} (Is uvicorn running on port 8000?)
        </div>
      )}

      {/* KPI Header */}
      <div className="grid grid-cols-2 md:grid-cols-6 gap-4">
        <KpiCard label="Contacted NDRs" value={kpis?.total_contacted ?? 0} />
        <KpiCard label="Rescued" value={`${kpis?.rescued_count ?? 0} (${kpis?.rescue_rate_pct ?? 0}%)`} accent="text-emerald-600" />
        <KpiCard label="Est. Freight Saved" value={`₹${kpis?.est_freight_saved_inr ?? 0}`} accent="text-emerald-600" />
        <KpiCard label="Escalated / Human" value={kpis?.escalated_count ?? 0} accent="text-amber-600" />
        <KpiCard label="AI Cost / Rescued" value={`₹${(kpis?.cost_per_rescued_inr ?? 0).toFixed(4)}`} sub="Target ≤ ₹10" />
        <KpiCard
          label="Avg Resolve Time"
          value={kpis?.avg_resolve_minutes != null ? `${kpis.avg_resolve_minutes}m` : '—'}
          sub="Target < 120m"
        />
      </div>

      {/* Filter Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 bg-white p-4 rounded-xl border border-slate-200">
        <div className="flex items-center gap-3">
          <span className="text-sm font-medium text-slate-600">Filter by Reason:</span>
          <select
            value={reasonFilter}
            onChange={(e) => setReasonFilter(e.target.value)}
            className="border border-slate-300 rounded-lg px-3 py-1.5 text-sm bg-white"
          >
            <option value="">All Reasons</option>
            <option value="CUSTOMER_NOT_REACHABLE">CUSTOMER_NOT_REACHABLE</option>
            <option value="ADDRESS_ISSUE">ADDRESS_ISSUE</option>
            <option value="COD_NOT_READY">COD_NOT_READY</option>
            <option value="CUSTOMER_REFUSED">CUSTOMER_REFUSED</option>
            <option value="FUTURE_DELIVERY_REQUESTED">FUTURE_DELIVERY_REQUESTED</option>
          </select>
        </div>
        <button
          type="button"
          onClick={() => load()}
          className="px-3 py-1.5 text-sm font-medium rounded-lg bg-slate-900 text-white hover:bg-slate-700"
        >
          Refresh
        </button>
      </div>

      {/* Shipments Table */}
      <div className="bg-white rounded-xl border border-slate-200 overflow-hidden">
        <table className="w-full text-left text-sm">
          <thead className="bg-slate-50 border-b border-slate-200 text-slate-600">
            <tr>
              <th className="px-4 py-3">AWB</th>
              <th className="px-4 py-3">Brand</th>
              <th className="px-4 py-3">Reason</th>
              <th className="px-4 py-3">COD</th>
              <th className="px-4 py-3">Lang</th>
              <th className="px-4 py-3">State</th>
              <th className="px-4 py-3">Mode</th>
              <th className="px-4 py-3">Action</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-100">
            {items.length === 0 ? (
              <tr>
                <td colSpan={8} className="px-4 py-8 text-center text-slate-400">
                  No NDRs yet. Open the <strong>Customer Chat</strong> tab to launch a live test NDR!
                </td>
              </tr>
            ) : (
              items.map((item) => (
                <tr
                  key={item.awb}
                  onClick={() => onSelectAwb(item.awb)}
                  className="hover:bg-slate-50 cursor-pointer transition"
                >
                  <td className="px-4 py-3 font-mono font-semibold text-indigo-600">
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onSelectAwb(item.awb);
                      }}
                      className="text-left hover:underline focus:outline-none focus:underline focus:ring-2 focus:ring-indigo-500 rounded"
                    >
                      {item.awb}
                    </button>
                  </td>
                  <td className="px-4 py-3">{item.brand}</td>
                  <td className="px-4 py-3 text-xs text-slate-600">{item.reason_code}</td>
                  <td className="px-4 py-3">₹{Math.round(item.cod_amount || 0)}</td>
                  <td className="px-4 py-3 uppercase text-xs font-medium">{item.language}</td>
                  <td className="px-4 py-3">
                    <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${BADGE_COLORS[item.conv_state] || 'bg-slate-100'}`}>
                      {item.conv_state}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <span className={`text-xs font-semibold ${item.mode === 'human' ? 'text-purple-700' : 'text-slate-500'}`}>
                      {item.mode === 'human' ? 'HUMAN' : 'BOT'}
                    </span>
                  </td>
                  <td className="px-4 py-3 font-mono text-xs">{item.final_action || '—'}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function KpiCard({ label, value, sub, accent = 'text-slate-900' }: { label: string; value: any; sub?: string; accent?: string }) {
  return (
    <div className="bg-white p-4 rounded-xl border border-slate-200">
      <div className="text-xs font-medium text-slate-500 uppercase tracking-wide">{label}</div>
      <div className={`text-2xl font-bold mt-1 ${accent}`}>{value}</div>
      {sub && <div className="text-xs text-slate-400 mt-0.5">{sub}</div>}
    </div>
  );
}
