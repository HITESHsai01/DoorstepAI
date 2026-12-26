import { useCallback, useEffect, useRef, useState } from 'react';
import { api, clearOpsKey, setOpsKey } from '../api';
import VoiceCallModal from '../components/VoiceCallModal';
import { playAudioOrFallback, stopAllAudio } from '../utils/speech';

interface Props {
  awb: string;
  onBack: () => void;
}

export default function ShipmentDetail({ awb, onBack }: Props) {
  const [data, setData] = useState<any>(null);
  const [replyText, setReplyText] = useState('');
  const [replySending, setReplySending] = useState(false);
  const [voiceResult, setVoiceResult] = useState<any>(null);
  const [playingVoice, setPlayingVoice] = useState(false);
  const [showVoiceModal, setShowVoiceModal] = useState(false);
  const [pollError, setPollError] = useState('');
  const [actionError, setActionError] = useState('');
  const [authRequired, setAuthRequired] = useState(false);
  const [opsKeyInput, setOpsKeyInput] = useState('');
  const requestIdRef = useRef(0);

  const load = useCallback(async () => {
    const requestId = ++requestIdRef.current;
    try {
      const res = await api.getShipmentDetail(awb);
      if (requestId !== requestIdRef.current) return;
      setData(res);
      setAuthRequired(false);
      setPollError('');
    } catch (e: any) {
      if (requestId !== requestIdRef.current) return;
      if (e?.status === 401) {
        clearOpsKey();
        setAuthRequired(true);
      }
      setPollError(e.message || `Failed to load shipment ${awb}`);
    }
  }, [awb]);

  useEffect(() => {
    let cancelled = false;
    let timerId: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      try {
        await load();
      } finally {
        if (!cancelled) {
          timerId = setTimeout(poll, 3000);
        }
      }
    };

    poll();
    return () => {
      cancelled = true;
      requestIdRef.current += 1;
      if (timerId !== undefined) clearTimeout(timerId);
      stopAllAudio();
    };
  }, [load]);

  const handleSaveOpsKey = (e: React.FormEvent) => {
    e.preventDefault();
    setOpsKey(opsKeyInput);
    setOpsKeyInput('');
    setAuthRequired(false);
    setPollError('');
    setActionError('');
    load();
  };

  const authPrompt = authRequired && (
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
  );

  if (!data && (pollError || authRequired)) {
    return (
      <div className="space-y-4">
        <button
          type="button"
          onClick={onBack}
          className="px-3 py-1.5 text-sm rounded-lg border border-slate-300 bg-white hover:bg-slate-50"
        >
          ← Back to Queue
        </button>
        {authPrompt}
        {pollError && !authRequired && (
          <div className="p-3 rounded-lg bg-rose-50 text-rose-700 text-sm border border-rose-200">
            {pollError}
          </div>
        )}
      </div>
    );
  }

  if (!data) return <div className="text-sm text-slate-500">Loading shipment {awb}...</div>;

  const { shipment, conversation, messages, timeline, outbox } = data;
  const isHuman = conversation?.mode === 'human';

  const handleTakeoverToggle = async () => {
    if (!conversation) return;
    setActionError('');
    try {
      if (isHuman) await api.release(conversation.id);
      else await api.takeover(conversation.id);
      await load();
    } catch (err: any) {
      if (err?.status === 401) {
        clearOpsKey();
        setAuthRequired(true);
      }
      setActionError(err.message || 'Failed to update conversation mode');
    }
  };

  const handleOpsSend = async (e: React.FormEvent) => {
    e.preventDefault();
    const submitted = replyText.trim();
    if (!submitted || !conversation || replySending) return;
    const rawDraft = replyText;
    setActionError('');
    setReplySending(true);
    try {
      await api.opsReply(conversation.id, submitted);
      setReplyText((current) => (current === rawDraft ? '' : current));
      await load();
    } catch (err: any) {
      if (err?.status === 401) {
        clearOpsKey();
        setAuthRequired(true);
      }
      setActionError(err.message || 'Failed to send manual reply');
    } finally {
      setReplySending(false);
    }
  };

  const handleVoice = async () => {
    setActionError('');
    try {
      const res = await api.triggerVoice(awb);
      setVoiceResult(res);
      await load();
    } catch (err: any) {
      if (err?.status === 401) {
        clearOpsKey();
        setAuthRequired(true);
      }
      setActionError(err.message || 'Failed to trigger voice fallback');
    }
  };

  const handlePlayVoiceCall = async () => {
    if (!voiceResult?.script) return;
    if (playingVoice) {
      stopAllAudio();
      setPlayingVoice(false);
      return;
    }
    setActionError('');
    setPlayingVoice(true);
    try {
      const res = await api.speakOpsScript(awb, voiceResult.script, voiceResult.language || 'en');
      playAudioOrFallback(
        res.audio,
        voiceResult.script,
        voiceResult.language || 'en',
        () => setPlayingVoice(false)
      );
    } catch (err: any) {
      setPlayingVoice(false);
      if (err?.status === 401) {
        clearOpsKey();
        setAuthRequired(true);
      }
      setActionError(err.message || 'Failed to play voice call');
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBack}
            className="px-3 py-1.5 text-sm rounded-lg border border-slate-300 bg-white hover:bg-slate-50"
          >
            ← Back to Queue
          </button>
          <h2 className="text-lg font-bold font-mono">{shipment.awb}</h2>
          <span className="text-sm text-slate-500">
            {shipment.brand} • ₹{Math.round(shipment.cod_amount)} • {shipment.reason_code}
          </span>
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleVoice}
            disabled={shipment.opt_out}
            className="px-3 py-1.5 text-sm font-medium rounded-lg bg-amber-500 text-white hover:bg-amber-600 disabled:opacity-40"
          >
            Trigger Voice Fallback
          </button>
          {conversation && (
            <button
              type="button"
              onClick={handleTakeoverToggle}
              className={`px-4 py-1.5 text-sm font-semibold rounded-lg text-white ${
                isHuman ? 'bg-emerald-600 hover:bg-emerald-700' : 'bg-purple-600 hover:bg-purple-700'
              }`}
            >
              {isHuman ? 'Release to Bot' : 'Take Over Thread'}
            </button>
          )}
        </div>
      </div>

      {authPrompt}

      {actionError && (
        <div className="p-3 rounded-lg bg-rose-50 text-rose-700 text-sm border border-rose-200 flex items-center justify-between gap-2">
          <span>{actionError}</span>
          <button
            type="button"
            onClick={() => setActionError('')}
            aria-label="Dismiss error"
            className="text-rose-700 hover:text-rose-900 font-semibold px-1.5"
          >
            ×
          </button>
        </div>
      )}

      {pollError && !authRequired && (
        <div className="p-3 rounded-lg bg-amber-50 text-amber-800 text-sm border border-amber-200">
          Refresh warning: {pollError}
        </div>
      )}

      {voiceResult && (
        <div className="p-4 rounded-xl bg-amber-50 border border-amber-200 text-sm flex flex-wrap items-start justify-between gap-3">
          <div className="flex-1 min-w-[220px]">
            <div className="font-semibold text-amber-900">Simulated Voice Call Placed ({voiceResult.language.toUpperCase()})</div>
            <p className="mt-1 text-amber-800">{voiceResult.script}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handlePlayVoiceCall}
              className="px-3.5 py-1.5 rounded-lg bg-amber-600 text-white text-xs font-semibold hover:bg-amber-700"
            >
              {playingVoice ? 'Stop' : 'Play Voice Call'}
            </button>
            {conversation && (
              <button
                type="button"
                onClick={() => {
                  stopAllAudio();
                  setPlayingVoice(false);
                  setShowVoiceModal(true);
                }}
                disabled={shipment.opt_out}
                className="px-3.5 py-1.5 rounded-lg bg-emerald-600 text-white text-xs font-semibold hover:bg-emerald-700 disabled:opacity-40"
              >
                Talk to AI (Live Call)
              </button>
            )}
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {/* Left: Conversation Thread + Manual Ops Reply */}
        <div className="lg:col-span-2 bg-white rounded-xl border border-slate-200 flex flex-col h-[540px]">
          <div className="px-4 py-3 border-b border-slate-200 flex justify-between items-center bg-slate-50 rounded-t-xl">
            <span className="font-semibold text-sm">Conversation Thread</span>
            <span className="text-xs font-mono text-slate-600">
              State: {conversation?.state} | Mode: {conversation?.mode?.toUpperCase()} | Cost: ₹{(conversation?.llm_cost_inr || 0).toFixed(4)}
            </span>
          </div>

          <div className="flex-1 overflow-y-auto p-4 space-y-3 bg-[#efeae2]">
            {messages.map((m: any) => (
              <div key={m.id} className={`flex ${m.sender === 'customer' ? 'justify-start' : 'justify-end'}`}>
                <div
                  className={`max-w-[78%] rounded-xl px-3.5 py-2 text-sm shadow-sm ${
                    m.sender === 'customer'
                      ? 'bg-white text-slate-900'
                      : m.sender === 'human_ops'
                      ? 'bg-purple-600 text-white'
                      : 'bg-[#d9fdd3] text-slate-900'
                  }`}
                >
                  <div className="text-[10px] uppercase font-semibold opacity-60 mb-0.5">{m.sender}</div>
                  <div>{m.text}</div>
                </div>
              </div>
            ))}
          </div>

          <form onSubmit={handleOpsSend} className="p-3 border-t border-slate-200 flex gap-2 bg-white rounded-b-xl">
            <input
              value={replyText}
              onChange={(e) => setReplyText(e.target.value)}
              disabled={shipment.opt_out}
              placeholder={shipment.opt_out ? 'Customer opted out (blocked)' : 'Send manual Ops reply...'}
              className="flex-1 border border-slate-300 rounded-lg px-3 py-2 text-sm"
            />
            <button
              type="submit"
              disabled={shipment.opt_out || replySending}
              className="px-4 py-2 rounded-lg bg-slate-900 text-white text-sm font-medium hover:bg-slate-700 disabled:opacity-40"
            >
              {replySending ? 'Sending...' : 'Send'}
            </button>
          </form>
        </div>

        {/* Right: Outbox + Forensic Audit Timeline */}
        <div className="space-y-4">
          <div className="bg-white rounded-xl border border-slate-200 p-4">
            <h3 className="font-semibold text-sm mb-2">TMS Write Outbox (Idempotent)</h3>
            {outbox.length === 0 ? (
              <p className="text-xs text-slate-400">No TMS write-backs yet.</p>
            ) : (
              <div className="space-y-2">
                {outbox.map((o: any) => (
                  <div key={o.id} className="text-xs p-2 rounded-lg bg-slate-50 border border-slate-200">
                    <div className="font-semibold">{o.action_type} — <span className="text-emerald-700">{o.status}</span></div>
                    <div className="font-mono text-[10px] text-slate-500 truncate">Key: {o.idempotency_key}</div>
                    <div className="text-slate-500">Attempts: {o.attempts}</div>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="bg-white rounded-xl border border-slate-200 p-4 max-h-[360px] overflow-y-auto">
            <h3 className="font-semibold text-sm mb-3">Audit Timeline (PII-Scrubbed)</h3>
            <ol className="space-y-2.5 border-l-2 border-slate-200 pl-3">
              {timeline.map((e: any) => (
                <li key={e.id} className="text-xs">
                  <div className="font-semibold text-slate-800">{e.event_type}</div>
                  {e.metadata && Object.keys(e.metadata).length > 0 && (
                    <div className="font-mono text-[11px] text-slate-500 break-all">{JSON.stringify(e.metadata)}</div>
                  )}
                </li>
              ))}
            </ol>
          </div>
        </div>
      </div>

      {conversation && (
        <VoiceCallModal
          isOpen={showVoiceModal}
          onClose={() => setShowVoiceModal(false)}
          onRefresh={load}
          awb={shipment.awb}
          brand={shipment.brand}
          convId={conversation.id}
          convMode={conversation.mode || 'bot'}
          initialLanguage={voiceResult?.language || conversation.language}
          initialMessages={messages}
          initialGreeting={voiceResult?.script}
          channel="ops"
          onAuthRequired={() => {
            clearOpsKey();
            setAuthRequired(true);
          }}
        />
      )}
    </div>
  );
}
