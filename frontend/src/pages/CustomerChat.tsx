import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api';
import VoiceCallModal from '../components/VoiceCallModal';
import {
  isBrowserSttSupported,
  isMediaRecorderSupported,
  playAudioOrFallback,
  startBrowserSpeechRecognition,
  stopAllAudio,
  toBcp47Lang,
  type SpeechRecognitionHandle,
} from '../utils/speech';

interface ChatMessage {
  id?: number | string;
  sender: string;
  text: string;
  created_at?: string;
}

type VoiceLang = 'en-IN' | 'hi-IN' | 'ta-IN';

export default function CustomerChat() {
  const [reasonCode, setReasonCode] = useState('CUSTOMER_NOT_REACHABLE');
  const [language, setLanguage] = useState('hinglish');
  const [awbInput, setAwbInput] = useState('');
  const [convId, setConvId] = useState<string | null>(null);
  const [chatToken, setChatToken] = useState<string | null>(null);
  const [awb, setAwb] = useState<string | null>(null);
  const [convMode, setConvMode] = useState<string>('bot');
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState('');
  const [starting, setStarting] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');

  const [voiceMode, setVoiceMode] = useState(false);
  const [voiceLang, setVoiceLang] = useState<VoiceLang>('en-IN');
  const [listening, setListening] = useState(false);
  const [isSpeaking, setIsSpeaking] = useState(false);
  const [voiceEngine, setVoiceEngine] = useState<'Whisper + Gemini TTS' | 'Browser Fallback' | null>(null);
  const [showVoiceModal, setShowVoiceModal] = useState(false);

  const activeConvRef = useRef<string | null>(null);
  const inFlightSendRef = useRef(0);
  const syncVersionRef = useRef(0);
  const voiceModeRef = useRef(false);
  const lastSpokenIdRef = useRef<number | string | null>(null);
  const lastSpokenTextRef = useRef<string | null>(null);
  const preferBrowserSttRef = useRef(false);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const recognitionRef = useRef<SpeechRecognitionHandle | null>(null);

  useEffect(() => {
    voiceModeRef.current = voiceMode;
    if (!voiceMode) {
      stopAllAudio();
      setIsSpeaking(false);
    }
  }, [voiceMode]);

  const stopActiveCapture = useCallback(() => {
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
      try {
        mediaRecorderRef.current.stop();
      } catch {
        // Ignore stop errors
      }
    }
    if (mediaStreamRef.current) {
      mediaStreamRef.current.getTracks().forEach((t) => t.stop());
      mediaStreamRef.current = null;
    }
    if (recognitionRef.current) {
      recognitionRef.current.stop();
      recognitionRef.current = null;
    }
    setListening(false);
  }, []);

  useEffect(() => {
    return () => {
      stopActiveCapture();
      stopAllAudio();
    };
  }, [stopActiveCapture]);

  const speakTextWithBackend = useCallback(
    async (targetConvId: string, targetToken: string | null, text: string, lang: VoiceLang) => {
      if (!text.trim()) return;
      let ttsAudio = null;
      try {
        const ttsRes = await api.speakChatReply(targetConvId, text, lang, targetToken);
        ttsAudio = ttsRes.audio;
      } catch {
        ttsAudio = null;
      }
      if (activeConvRef.current !== targetConvId) return;
      if (!voiceModeRef.current) return;
      setVoiceEngine(ttsAudio?.provider === 'gemini_tts' ? 'Whisper + Gemini TTS' : 'Browser Fallback');
      setIsSpeaking(true);
      playAudioOrFallback(ttsAudio, text, lang, () => setIsSpeaking(false));
    },
    []
  );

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
          if (res.mode) setConvMode(res.mode);
          const nextMsgs: ChatMessage[] = res.messages.map((m: any) => ({
            id: m.id,
            sender: m.sender,
            text: m.text,
            created_at: m.created_at,
          }));
          setMessages(nextMsgs);

          if (voiceModeRef.current && !showVoiceModal && nextMsgs.length > 0) {
            const latest = nextMsgs[nextMsgs.length - 1];
            const isSpeakable = latest.sender === 'bot' || latest.sender === 'human_ops';
            const fingerprint = `${latest.sender}:${latest.text}`;
            const alreadySeenById = latest.id !== undefined && latest.id === lastSpokenIdRef.current;
            const alreadySeenByText =
              lastSpokenIdRef.current === null && fingerprint === lastSpokenTextRef.current;

            if (isSpeakable && !alreadySeenById && !alreadySeenByText) {
              lastSpokenIdRef.current = latest.id ?? null;
              lastSpokenTextRef.current = fingerprint;
              speakTextWithBackend(convId, chatToken, latest.text, voiceLang);
            } else if (isSpeakable && latest.id !== undefined && lastSpokenIdRef.current === null) {
              lastSpokenIdRef.current = latest.id;
            }
          }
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
  }, [convId, chatToken, voiceLang, showVoiceModal, speakTextWithBackend]);

  const refreshMessagesNow = useCallback(async () => {
    if (!convId || !chatToken) return;
    try {
      const res = await api.getChatMessages(convId, chatToken);
      if (activeConvRef.current !== convId) return;
      if (res.mode) setConvMode(res.mode);
      if (Array.isArray(res.messages)) {
        const nextMsgs: ChatMessage[] = res.messages.map((m: any) => ({
          id: m.id,
          sender: m.sender,
          text: m.text,
          created_at: m.created_at,
        }));
        setMessages(nextMsgs);
        if (nextMsgs.length > 0) {
          const latest = nextMsgs[nextMsgs.length - 1];
          lastSpokenIdRef.current = latest.id ?? null;
          lastSpokenTextRef.current = `${latest.sender}:${latest.text}`;
        }
      }
    } catch {
      // Ignore transient refresh errors
    }
  }, [convId, chatToken]);

  const handleLanguageChange = (nextLang: string) => {
    setLanguage(nextLang);
    const bcp = toBcp47Lang(nextLang) as VoiceLang;
    setVoiceLang(bcp);
  };

  const handleToggleVoiceMode = () => {
    setVoiceMode((prev) => {
      const next = !prev;
      if (next && messages.length > 0) {
        const latest = messages[messages.length - 1];
        lastSpokenIdRef.current = latest.id ?? null;
        lastSpokenTextRef.current = `${latest.sender}:${latest.text}`;
      }
      return next;
    });
  };

  const handleStart = async () => {
    if (starting || sending) return;
    stopActiveCapture();
    stopAllAudio();
    setIsSpeaking(false);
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
      lastSpokenIdRef.current = null;
      lastSpokenTextRef.current = null;
      setSending(false);
      setConvId(res.conversation_id);
      setChatToken(res.chat_token || null);
      setAwb(res.awb);
      setConvMode('bot');
      const initialMessages: ChatMessage[] = res.messages.map((m: any, i: number) => ({
        id: `init-${i}`,
        sender: 'bot',
        text: m.text,
      }));
      setMessages(initialMessages);

      if (voiceModeRef.current && initialMessages.length > 0) {
        const openerText = initialMessages.map((m) => m.text).join(' ').trim();
        lastSpokenTextRef.current = `bot:${openerText}`;
        speakTextWithBackend(res.conversation_id, res.chat_token || null, openerText, voiceLang);
      }
    } catch (e: any) {
      setError(e.message || 'Could not start chat');
    } finally {
      setStarting(false);
    }
  };

  const sendTextTurn = useCallback(
    async (text: string, options?: { fromVoiceFallback?: boolean }) => {
      if (!convId || sending) return;
      const targetConvId = convId;
      const targetChatToken = chatToken;
      const tempId = `optimistic-${Date.now()}-${Math.random().toString(36).slice(2)}`;

      setError('');
      setMessages((prev) => [...prev, { id: tempId, sender: 'customer', text }]);
      setSending(true);
      inFlightSendRef.current += 1;
      syncVersionRef.current += 1;

      try {
        const res = await api.sendChatMessage(targetConvId, text, targetChatToken);
        if (activeConvRef.current !== targetConvId) return;
        if (res.messages?.length) {
          const botMsgs: ChatMessage[] = res.messages.map((m: any, i: number) => ({
            id: `bot-${Date.now()}-${i}`,
            sender: 'bot',
            text: m.text,
          }));
          setMessages((prev) => [...prev, ...botMsgs]);

          const joined = botMsgs.map((m) => m.text).join(' ').trim();
          if (joined && (voiceModeRef.current || options?.fromVoiceFallback)) {
            lastSpokenIdRef.current = null;
            lastSpokenTextRef.current = `bot:${botMsgs[botMsgs.length - 1].text}`;
            if (options?.fromVoiceFallback) {
              setVoiceEngine('Browser Fallback');
              setIsSpeaking(true);
              playAudioOrFallback(null, joined, voiceLang, () => setIsSpeaking(false));
            } else {
              speakTextWithBackend(targetConvId, targetChatToken, joined, voiceLang);
            }
          }
        }
      } catch (e: any) {
        if (activeConvRef.current !== targetConvId) return;
        setMessages((prev) => prev.filter((m) => m.id !== tempId));
        if (!options?.fromVoiceFallback) {
          setInput((curr) => (curr === '' ? text : curr));
        }
        setError(e.message || 'Failed to send message');
      } finally {
        inFlightSendRef.current = Math.max(0, inFlightSendRef.current - 1);
        syncVersionRef.current += 1;
        if (activeConvRef.current === targetConvId) {
          setSending(false);
        }
      }
    },
    [convId, chatToken, sending, voiceLang, speakTextWithBackend]
  );

  const handleSend = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || !convId || sending) return;
    const text = input.trim();
    setInput('');
    await sendTextTurn(text);
  };

  const launchBrowserStt = useCallback(() => {
    if (!isBrowserSttSupported()) {
      setError('Speech recognition is not supported in this browser. Please type your reply.');
      return;
    }
    setListening(true);
    setVoiceEngine('Browser Fallback');
    recognitionRef.current = startBrowserSpeechRecognition(
      voiceLang,
      (transcript) => {
        setListening(false);
        recognitionRef.current = null;
        void sendTextTurn(transcript, { fromVoiceFallback: true });
      },
      (errMsg) => {
        setError(errMsg);
        setListening(false);
        recognitionRef.current = null;
      },
      () => {
        setListening(false);
        recognitionRef.current = null;
      }
    );
  }, [voiceLang, sendTextTurn]);

  const handleMicClick = async () => {
    if (!convId || starting) return;

    if (listening) {
      stopActiveCapture();
      return;
    }

    if (isSpeaking) {
      stopAllAudio();
      setIsSpeaking(false);
    }

    if (sending) return;
    setError('');
    stopAllAudio();

    if (!isMediaRecorderSupported() || preferBrowserSttRef.current) {
      launchBrowserStt();
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      mediaStreamRef.current = stream;
      const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
        ? 'audio/webm;codecs=opus'
        : MediaRecorder.isTypeSupported('audio/webm')
        ? 'audio/webm'
        : '';
      const recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      const chunks: BlobPart[] = [];
      const targetConvId = convId;
      const targetToken = chatToken;
      const targetLang = voiceLang;

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) {
          chunks.push(ev.data);
        }
      };

      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        if (mediaStreamRef.current === stream) {
          mediaStreamRef.current = null;
        }
        mediaRecorderRef.current = null;
        setListening(false);

        const blob = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' });
        if (blob.size === 0 || activeConvRef.current !== targetConvId) return;

        setSending(true);
        inFlightSendRef.current += 1;
        syncVersionRef.current += 1;
        try {
          const res = await api.sendVoiceTurn(targetConvId, blob, targetLang, targetToken);
          if (activeConvRef.current !== targetConvId) return;

          const appended: ChatMessage[] = [
            { id: `voice-cust-${Date.now()}`, sender: 'customer', text: res.transcript },
          ];
          if (res.messages?.length) {
            res.messages.forEach((m, i) => {
              appended.push({ id: `voice-bot-${Date.now()}-${i}`, sender: 'bot', text: m.text });
            });
          }
          setMessages((prev) => [...prev, ...appended]);

          const usedPrimaryTts = res.audio?.provider === 'gemini_tts';
          setVoiceEngine(usedPrimaryTts ? 'Whisper + Gemini TTS' : 'Browser Fallback');

          if (res.messages?.length) {
            const replyText = res.messages.map((m) => m.text).join(' ').trim();
            lastSpokenIdRef.current = null;
            lastSpokenTextRef.current = `bot:${res.messages[res.messages.length - 1].text}`;
            setIsSpeaking(true);
            playAudioOrFallback(res.audio, replyText, targetLang, () => setIsSpeaking(false));
          }
        } catch (err: any) {
          if (activeConvRef.current !== targetConvId) return;
          const isServerOrNetworkError = !err?.status || err.status >= 500;
          if (isServerOrNetworkError && isBrowserSttSupported()) {
            preferBrowserSttRef.current = true;
            setError('Cloud voice STT unavailable—switched to browser speech fallback. Speak now.');
            launchBrowserStt();
          } else {
            setError(err?.message || 'Voice turn failed');
          }
        } finally {
          inFlightSendRef.current = Math.max(0, inFlightSendRef.current - 1);
          syncVersionRef.current += 1;
          if (activeConvRef.current === targetConvId) {
            setSending(false);
          }
        }
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      setListening(true);
    } catch {
      preferBrowserSttRef.current = true;
      launchBrowserStt();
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
            onChange={(e) => handleLanguageChange(e.target.value)}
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
        <div className="bg-[#075e54] text-white px-4 py-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="font-semibold text-sm">Dellivery NDR Assistant</div>
            <div className="text-xs text-emerald-100">{awb ? `AWB: ${awb}` : 'Select a scenario to start'}</div>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {voiceEngine && (
              <span className="text-[11px] bg-black/20 text-emerald-100 px-2 py-0.5 rounded-full">
                {voiceEngine}
              </span>
            )}
            <select
              aria-label="Voice Language"
              value={voiceLang}
              onChange={(e) => setVoiceLang(e.target.value as VoiceLang)}
              className="text-xs bg-emerald-800 text-white border border-emerald-600 rounded-md px-2 py-1"
            >
              <option value="en-IN">en-IN</option>
              <option value="hi-IN">hi-IN</option>
              <option value="ta-IN">ta-IN</option>
            </select>
            <button
              type="button"
              onClick={handleToggleVoiceMode}
              className={`text-xs px-2.5 py-1 rounded-full font-medium transition ${
                voiceMode
                  ? 'bg-amber-400 text-slate-900'
                  : 'bg-emerald-700 text-white hover:bg-emerald-600'
              }`}
            >
              Voice Mode: {voiceMode ? 'On' : 'Off'}
            </button>
            {convId && (
              <button
                type="button"
                onClick={() => {
                  stopActiveCapture();
                  stopAllAudio();
                  setIsSpeaking(false);
                  setShowVoiceModal(true);
                }}
                className="text-xs px-2.5 py-1 rounded-full font-semibold bg-white text-[#075e54] hover:bg-emerald-50 transition"
              >
                Live Voice Call
              </button>
            )}
          </div>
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
            placeholder={convId ? 'Type or use Speak (EN / Hinglish / हिन्दी / தமிழ்)...' : 'Start a chat first'}
            className="flex-1 bg-white border border-slate-300 rounded-full px-4 py-2 text-sm"
          />
          <button
            type="button"
            onClick={handleMicClick}
            disabled={!convId || starting || (sending && !listening)}
            className={`px-4 py-2 rounded-full text-sm font-medium transition disabled:opacity-40 ${
              listening
                ? 'bg-rose-600 text-white hover:bg-rose-700'
                : isSpeaking
                ? 'bg-amber-500 text-white hover:bg-amber-600'
                : 'bg-slate-700 text-white hover:bg-slate-800'
            }`}
          >
            {listening ? 'Stop' : isSpeaking ? 'Stop Audio' : 'Speak'}
          </button>
          <button
            type="submit"
            disabled={!convId || sending}
            className="px-5 py-2 rounded-full bg-[#075e54] text-white text-sm font-medium hover:bg-emerald-800 disabled:opacity-40"
          >
            Send
          </button>
        </form>
      </div>

      {convId && awb && (
        <VoiceCallModal
          isOpen={showVoiceModal}
          onClose={() => {
            setShowVoiceModal(false);
            void refreshMessagesNow();
          }}
          onRefresh={refreshMessagesNow}
          awb={awb}
          brand="Dellivery Order"
          convId={convId}
          convMode={convMode}
          initialLanguage={voiceLang}
          initialMessages={messages}
          channel="chat"
          chatToken={chatToken}
        />
      )}
    </div>
  );
}
