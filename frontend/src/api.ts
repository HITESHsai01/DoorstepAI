const API_BASE = import.meta.env.VITE_API_BASE || 'http://127.0.0.1:8000';
const OPS_API_KEY = import.meta.env.VITE_OPS_API_KEY || '';
const CHAT_API_KEY = import.meta.env.VITE_CHAT_API_KEY || '';

function opsHeaders(): Record<string, string> {
  return OPS_API_KEY ? { 'X-Ops-Key': OPS_API_KEY } : {};
}

function chatStartHeaders(): Record<string, string> {
  return CHAT_API_KEY ? { 'X-Chat-Key': CHAT_API_KEY } : {};
}

function chatTokenHeaders(chatToken?: string | null): Record<string, string> {
  return chatToken ? { 'X-Chat-Token': chatToken } : {};
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(options?.headers as Record<string, string> | undefined),
    },
  });
  if (!res.ok) {
    const err = await res.text();
    throw new Error(err || `HTTP ${res.status}`);
  }
  return res.json();
}

export const api = {
  getKpis: () => request<any>('/api/ops/kpis', { headers: opsHeaders() }),
  listShipments: (params?: { status?: string; reason_code?: string }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set('status', params.status);
    if (params?.reason_code) qs.set('reason_code', params.reason_code);
    const q = qs.toString();
    return request<{ items: any[] }>(`/api/ops/shipments${q ? `?${q}` : ''}`, {
      headers: opsHeaders(),
    });
  },
  getShipmentDetail: (awb: string) =>
    request<any>(`/api/ops/shipments/${awb}`, { headers: opsHeaders() }),
  takeover: (convId: string, agentName = 'Gurugram Ops') =>
    request<any>(`/api/ops/conversations/${convId}/takeover`, {
      method: 'POST',
      headers: opsHeaders(),
      body: JSON.stringify({ agent_name: agentName }),
    }),
  release: (convId: string) =>
    request<any>(`/api/ops/conversations/${convId}/release`, {
      method: 'POST',
      headers: opsHeaders(),
    }),
  opsReply: (convId: string, text: string) =>
    request<any>(`/api/ops/conversations/${convId}/reply`, {
      method: 'POST',
      headers: opsHeaders(),
      body: JSON.stringify({ text, agent_name: 'Gurugram Ops' }),
    }),
  triggerVoice: (awb: string) =>
    request<any>(`/api/ops/shipments/${awb}/voice-fallback`, {
      method: 'POST',
      headers: opsHeaders(),
    }),
  startChat: (payload: { awb?: string; reason_code: string; language: string }) =>
    request<any>('/api/chat/start', {
      method: 'POST',
      headers: chatStartHeaders(),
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
};
