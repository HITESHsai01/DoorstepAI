import type { SynthesizedAudio } from './utils/speech';

const API_BASE = import.meta.env.VITE_API_BASE ?? (import.meta.env.DEV ? 'http://127.0.0.1:8000' : '');
const OPS_KEY_STORAGE = 'doorstep_ops_key';

export interface VoiceTurnResponse {
  transcript: string;
  messages: Array<{ text: string }>;
  audio: SynthesizedAudio | null;
  state?: string;
  mode?: string;
}

export interface ApiError extends Error {
  status?: number;
}

export function getOpsKey(): string {
  try {
    return window.sessionStorage.getItem(OPS_KEY_STORAGE) || '';
  } catch {
    return '';
  }
}

export function setOpsKey(key: string): void {
  try {
    const trimmed = key.trim();
    if (trimmed) {
      window.sessionStorage.setItem(OPS_KEY_STORAGE, trimmed);
    } else {
      window.sessionStorage.removeItem(OPS_KEY_STORAGE);
    }
  } catch {
    // Ignore storage access errors in restricted environments
  }
}

export function clearOpsKey(): void {
  try {
    window.sessionStorage.removeItem(OPS_KEY_STORAGE);
  } catch {
    // Ignore storage access errors in restricted environments
  }
}

function chatTokenHeaders(chatToken?: string | null): Record<string, string> {
  return chatToken ? { 'X-Chat-Token': chatToken } : {};
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const needsOpsKey = path.startsWith('/api/ops/') || path.startsWith('/api/voice/ops/');
  const opsKey = needsOpsKey ? getOpsKey() : '';
  const isFormData = typeof FormData !== 'undefined' && options?.body instanceof FormData;
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      ...(isFormData ? {} : { 'Content-Type': 'application/json' }),
      ...(opsKey ? { 'X-Ops-Key': opsKey } : {}),
      ...(options?.headers as Record<string, string> | undefined),
    },
  });
  if (!res.ok) {
    const errText = await res.text();
    const err: ApiError = new Error(errText || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export const api = {
  getKpis: () => request<any>('/api/ops/kpis'),
  listShipments: (params?: { status?: string; reason_code?: string }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set('status', params.status);
    if (params?.reason_code) qs.set('reason_code', params.reason_code);
    const q = qs.toString();
    return request<{ items: any[] }>(`/api/ops/shipments${q ? `?${q}` : ''}`);
  },
  getShipmentDetail: (awb: string) => request<any>(`/api/ops/shipments/${awb}`),
  takeover: (convId: string, agentName = 'Gurugram Ops') =>
    request<any>(`/api/ops/conversations/${convId}/takeover`, {
      method: 'POST',
      body: JSON.stringify({ agent_name: agentName }),
    }),
  release: (convId: string) =>
    request<any>(`/api/ops/conversations/${convId}/release`, {
      method: 'POST',
    }),
  opsReply: (convId: string, text: string) =>
    request<any>(`/api/ops/conversations/${convId}/reply`, {
      method: 'POST',
      body: JSON.stringify({ text, agent_name: 'Gurugram Ops' }),
    }),
  triggerVoice: (awb: string) =>
    request<any>(`/api/ops/shipments/${awb}/voice-fallback`, {
      method: 'POST',
    }),
  speakOpsScript: (awb: string, text: string, language: string) =>
    request<{ audio: SynthesizedAudio | null }>(`/api/voice/ops/${awb}/speak`, {
      method: 'POST',
      body: JSON.stringify({ text, language }),
    }),
  sendOpsVoiceTurn: (
    convId: string,
    payload: { audio?: Blob; transcript?: string; language?: string }
  ) => {
    if (payload.audio) {
      const formData = new FormData();
      formData.append('audio', payload.audio, 'recording.webm');
      if (payload.language) formData.append('language', payload.language);
      if (payload.transcript) formData.append('transcript', payload.transcript);
      return request<VoiceTurnResponse>(`/api/voice/ops/${convId}/turn`, {
        method: 'POST',
        body: formData,
      });
    }
    return request<VoiceTurnResponse>(`/api/voice/ops/${convId}/turn`, {
      method: 'POST',
      body: JSON.stringify({
        transcript: payload.transcript || '',
        language: payload.language,
      }),
    });
  },
  startChat: (payload: { awb?: string; reason_code: string; language: string }) =>
    request<any>('/api/chat/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getChatMessages: (convId: string, chatToken?: string | null) =>
    request<any>(`/api/chat/${convId}/messages`, {
      headers: chatTokenHeaders(chatToken),
    }),
  sendChatMessage: (convId: string, text: string, chatToken?: string | null) =>
    request<any>(`/api/chat/${convId}/messages`, {
      method: 'POST',
      headers: chatTokenHeaders(chatToken),
      body: JSON.stringify({ text }),
    }),
  sendVoiceTurn: (
    convId: string,
    audioBlob: Blob,
    language: string,
    chatToken?: string | null
  ) => {
    const formData = new FormData();
    formData.append('audio', audioBlob, 'recording.webm');
    formData.append('language', language);
    return request<VoiceTurnResponse>(`/api/voice/chat/${convId}/turn`, {
      method: 'POST',
      headers: chatTokenHeaders(chatToken),
      body: formData,
    });
  },
  sendChatVoiceTurn: (
    convId: string,
    payload: { audio?: Blob; transcript?: string; language?: string },
    chatToken?: string | null
  ) => {
    if (payload.audio) {
      const formData = new FormData();
      formData.append('audio', payload.audio, 'recording.webm');
      if (payload.language) formData.append('language', payload.language);
      if (payload.transcript) formData.append('transcript', payload.transcript);
      return request<VoiceTurnResponse>(`/api/voice/chat/${convId}/turn`, {
        method: 'POST',
        headers: chatTokenHeaders(chatToken),
        body: formData,
      });
    }
    return request<VoiceTurnResponse>(`/api/voice/chat/${convId}/turn`, {
      method: 'POST',
      headers: chatTokenHeaders(chatToken),
      body: JSON.stringify({
        transcript: payload.transcript || '',
        language: payload.language,
      }),
    });
  },
  speakChatReply: (
    convId: string,
    text: string,
    language: string,
    chatToken?: string | null
  ) =>
    request<{ audio: SynthesizedAudio | null }>(`/api/voice/chat/${convId}/speak`, {
      method: 'POST',
      headers: chatTokenHeaders(chatToken),
      body: JSON.stringify({ text, language }),
    }),
};
