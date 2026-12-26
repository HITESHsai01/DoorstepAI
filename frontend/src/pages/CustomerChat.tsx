import { useState } from 'react';
import { api } from '../api';

export default function CustomerChat() {
  const [reasonCode, setReasonCode] = useState('CUSTOMER_NOT_REACHABLE');
  const [language, setLanguage] = useState('hinglish');
  const [awbInput, setAwbInput] = useState('');
  const [convId, setConvId] = useState<string | null>(null);
  const [awb, setAwb] = useState<string | null>(null);
  const [messages, setMessages] = useState<Array<{ sender: string; text: string }>>([]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const handleStart = async () => {
    setLoading(true);
    setError('');
    try {
      const res = await api.startChat({
        awb: awbInput.trim() || undefined,
        reason_code: reasonCode,
        language,
      });
      setConvId(res.conversation_id);
      setAwb(res.awb);
      setMessages(res.messages.map((m: any) => ({ sender: 'bot', text: m.text })));
    } catch (e: any) {
      setError(e.message || 'Could not start chat');
    } finally {
      setLoading(false);
    }
  };

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || !convId) return;
    const text = input.trim();
    setInput('');
    setMessages((prev) => [...prev, { sender: 'customer', text }]);
    setLoading(true);
    try {
      const res = await api.sendChatMessage(convId, text);
      if (res.messages?.length) {
        setMessages((prev) => [...prev, ...res.messages.map((m: any) => ({ sender: 'bot', text: m.text }))]);
      }
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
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
          disabled={loading}
          className="w-full py-2.5 rounded-lg bg-emerald-600 text-white font-semibold text-sm hover:bg-emerald-700 disabled:opacity-50"
        >
          {loading ? 'Starting...' : 'Start WhatsApp Rescue Chat'}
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
            <div key={idx} className={`flex ${m.sender === 'customer' ? 'justify-end' : 'justify-start'}`}>
              <div
                className={`max-w-[78%] rounded-xl px-3.5 py-2 text-sm shadow-sm ${
                  m.sender === 'customer' ? 'bg-[#d9fdd3] text-slate-900' : 'bg-white text-slate-900'
                }`}
              >
                {m.text}
              </div>
            </div>
          ))}
        </div>

        <form onSubmit={handleSend} className="p-3 bg-slate-100 border-t border-slate-200 flex gap-2">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            disabled={!convId || loading}
            placeholder={convId ? 'Type as customer (EN / Hinglish / हिन्दी / தமிழ்)...' : 'Start a chat first'}
            className="flex-1 bg-white border border-slate-300 rounded-full px-4 py-2 text-sm"
          />
          <button
            type="submit"
            disabled={!convId || loading}
            className="px-5 py-2 rounded-full bg-[#075e54] text-white text-sm font-medium hover:bg-emerald-800 disabled:opacity-40"
          >
            Send
          </button>
        </form>
      </div>
    </div>
  );
}