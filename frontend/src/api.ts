const API_BASE = import.meta.env.VITE_API_BASE || 'http://127.0.0.1:8000';

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) {
    const err = await res.text();
    throw new Error(err || `HTTP ${res.status}`);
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
    request<any>(`/api/ops/conversations/${convId}/release`, { method: 'POST' }),
  opsReply: (convId: string, text: string) =>
    request<any>(`/api/ops/conversations/${convId}/reply`, {
      method: 'POST',
      body: JSON.stringify({ text, agent_name: 'Gurugram Ops' }),
    }),
  triggerVoice: (awb: string) =>
    request<any>(`/api/ops/shipments/${awb}/voice-fallback`, { method: 'POST' }),
  startChat: (payload: { awb?: string; reason_code: string; language: string }) =>
    request<any>('/api/chat/start', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getChatMessages: (convId: string) => request<any>(`/api/chat/${convId}/messages`),
  sendChatMessage: (convId: string, text: string) =>
    request<any>(`/api/chat/${convId}/messages`, {
      method: 'POST',
      body: JSON.stringify({ text }),
    }),
};