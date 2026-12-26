import { useEffect, useRef, useState } from 'react';
import { api } from '../api';

interface ChatMessage {
  id?: number | string;
  sender: string;
  text: string;
  created_at?: string;
}

export default function CustomerChat() {
  const [reasonCode, setReasonCode] = useState('CUSTOMER_NOT_REACHABLE');
  const [language, setLanguage] = useState('hinglish');
  const [awbInput, setAwbInput] = useState('');
  const [convId, setConvId] = useState<string | null>(null);
  const [chatToken, setChatToken] = useState<string | null>(null);
  const [awb, setAwb] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [starting, setStarting] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');

  const activeConvRef = useRef<string | null>(null);
  const inFlightSendRef = useRef(0);
  const syncVersionRef = useRef(0);

  useEffect(() => {
    if (!convId || !chatToken) return;
    let cancelled = false;
    let pollReqId = 0;
    let timerId: ReturnType<typeof setTimeout> | undefined;

    const pollMessages = async () => {
      const currentPollId = ++pollReqId;
      const syncSnapshot = syncVersionRef.current;
      try {
        const res = await api.getChatMessages(convId, chatToken);
        if (cancelled || currentPollId !== pollReqId) return;
        if (syncVersionRef.current !== syncSnapshot || inFlightSendRef.current > 0) return;
        if (Array.isArray(res.messages)) {
          setMessages(
            res.messages.map((m: any) => ({
              id: m.id,
              sender: m.sender,
              text: m.text,
              created_at: m.created_at,
            }))
          );
        }
      } catch {
        // Ignore transient poll errors so existing chat stays visible
      } finally {
        if (!cancelled) {
          timerId = setTimeout(pollMessages, 3000);
        }
      }
    };

    timerId = setTimeout(pollMessages, 3000);
    return () => {
      cancelled = true;
      if (timerId !== undefined) clearTimeout(timerId);
    };
  }, [convId, chatToken]);

  const handleStart = async () => {
    if (starting || sending) return;
    setStarting(true);
    setError('');
    try {
      const res = await api.startChat({
        awb: awbInput.trim() || undefined,
        reason_code: reasonCode,
        language,
      });
      syncVersionRef.current += 1;
      activeConvRef.current = res.conversation_id;
      setSending(false);
      setConvId(res.conversation_id);
      setChatToken(res.chat_token || null);
      setAwb(res.awb);
      setMessages(res.messages.map((m: any, i: number) => ({ id: `init-${i}`, sender: 'bot', text: m.text })));
    } catch (e: any) {
      setError(e.message || 'Could not start chat');
    } finally {
      setStarting(false);
    }
  };

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || !convId || sending) return;

    const targetConvId = convId;
    const targetChatToken = chatToken;
    const text = input.trim();
    const tempId = `optimistic-${Date.now()}-${Math.random().toString(36).slice(2)}`;

    setError('');
    setInput('');
    setMessages((prev) => [...prev, { id: tempId, sender: 'customer', text }]);
    setSending(true);
    inFlightSendRef.current += 1;
    syncVersionRef.current += 1;

    try {
      const res = await api.sendChatMessage(targetConvId, text, targetChatToken);
      if (activeConvRef.current !== targetConvId) return;
      if (res.messages?.length) {
        setMessages((prev) => [
          ...prev,
          ...res.messages.map((m: any, i: number) => ({
            id: `bot-${Date.now()}-${i}`,
            sender: 'bot',
            text: m.text,
          })),
        ]);
      }
    } catch (e: any) {
      if (activeConvRef.current !== targetConvId) return;
      setMessages((prev) => prev.filter((m) => m.id !== tempId));
      setInput((curr) => (curr === '' ? text : curr));
      setError(e.message || 'Failed to send message');
    } finally {
      inFlightSendRef.current = Math.max(0, inFlightSendRef.current - 1);
      syncVersionRef.current += 1;
      if (activeConvRef.current === targetConvId) {
        setSending(false);
      }
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
      {/* Left: Scenario Launcher */}
      <div className="bg-white p-5 rounded-xl border border-slate-200 space-y-4 h-fit">
        <h2 className="font-bold text-base">Launch Live TMS NDR</h2>
        <p className="text-xs text-slate-500">
          Picks an open NDR from Dellivery&apos;s TMS sandbox matching your scenario (or enter a specific AWB) and starts an AI rescue chat.
        </p>

        <div>
          <label className="block text-xs font-medium text-slate-600 mb-1">Specific AWB (Optional)</label>
          <input
            value={awbInput}
            onChange={(e) => setAwbInput(e.target.value)}
            placeholder="Leave blank to auto-pick open NDR"
            className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm"
          />
        </div>

        <div>
          <label className="block text-xs font-medium text-slate-600 mb-1">NDR Reason</label>
          <select
            value={reasonCode}
            onChange={(e) => setReasonCode(e.target.value)}
            className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm bg-white"
          >
            <option value="CUSTOMER_NOT_REACHABLE">CUSTOMER_NOT_REACHABLE</option>
            <option value="ADDRESS_ISSUE">ADDRESS_ISSUE</option>
            <option value="COD_NOT_READY">COD_NOT_READY</option>
            <option value="CUSTOMER_REFUSED">CUSTOMER_REFUSED</option>
          </select>
        </div>

        <div>
          <label className="block text-xs font-medium text-slate-600 mb-1">Language</label>
          <select
            value={language}
            onChange={(e) => setLanguage(e.target.value)}
            className="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm bg-white"
          >
            <option value="en">English</option>
            <option value="hinglish">Hinglish (Roman)</option>
            <option value="hi">Hindi (हिन्दी)</option>
            <option value="ta">Tamil (தமிழ்)</option>
          </select>
        </div>

        <button
          onClick={handleStart}
          disabled={starting || sending}
          className="w-full py-2.5 rounded-lg bg-emerald-600 text-white font-semibold text-sm hover:bg-emerald-700 disabled:opacity-50"
        >
          {starting ? 'Starting...' : 'Start WhatsApp Rescue Chat'}
        </button>

        {error && <div className="text-xs text-rose-600 bg-rose-50 p-2 rounded">{error}</div>}
      </div>

      {/* Right: WhatsApp-style Phone Frame */}
      <div className="lg:col-span-2 bg-white rounded-2xl border border-slate-200 overflow-hidden flex flex-col h-[560px] shadow-sm">
        <div className="bg-[#075e54] text-white px-4 py-3 flex items-center justify-between">
          <div>
            <div className="font-semibold text-sm">Dellivery NDR Assistant</div>
            <div className="text-xs text-emerald-100">{awb ? `AWB: ${awb}` : 'Select a scenario to start'}</div>
          </div>
          <span className="text-xs bg-emerald-700 px-2 py-0.5 rounded-full">WhatsApp Simulator</span>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-3 bg-[#efeae2]">
          {messages.map((m, idx) => (
            <div key={m.id ?? idx} className={`flex ${m.sender === 'customer' ? 'justify-end' : 'justify-start'}`}>
              <div
                className={`max-w-[78%] rounded-xl px-3.5 py-2 text-sm shadow-sm ${
                  m.sender === 'customer'
                    ? 'bg-[#d9fdd3] text-slate-900'
                    : m.sender === 'human_ops'
                    ? 'bg-purple-50 text-slate-900 border border-purple-200'
                    : 'bg-white text-slate-900'
                }`}
              >
                {m.sender === 'human_ops' && (
                  <div className="text-[10px] uppercase font-semibold text-purple-700 mb-0.5">
                    Ops Agent
                  </div>
                )}
                <div>{m.text}</div>
              </div>
            </div>
          ))}
        </div>

        <form onSubmit={handleSend} className="p-3 bg-slate-100 border-t border-slate-200 flex gap-2">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={!convId}
            placeholder={convId ? 'Type as customer (EN / Hinglish / हिन्दी / தமிழ்)...' : 'Start a chat first'}
            className="flex-1 bg-white border border-slate-300 rounded-full px-4 py-2 text-sm"
          />
          <button
            type="submit"
            disabled={!convId || sending}
            className="px-5 py-2 rounded-full bg-[#075e54] text-white text-sm font-medium hover:bg-emerald-800 disabled:opacity-40"
          >
            Send
          </button>
        </form>
      </div>
    </div>
  );
}
