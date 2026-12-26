import { useState } from 'react';
import CustomerChat from './pages/CustomerChat';
import OpsConsole from './pages/OpsConsole';
import ShipmentDetail from './pages/ShipmentDetail';

export default function App() {
  const [tab, setTab] = useState<'ops' | 'chat'>('ops');
  const [selectedAwb, setSelectedAwb] = useState<string | null>(null);

  return (
    <div className="min-h-screen bg-slate-50">
      <header className="bg-slate-900 text-white px-6 py-3.5 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <span className="font-bold text-lg tracking-tight">Doorstep AI</span>
          <span className="text-xs bg-emerald-500/20 text-emerald-300 px-2 py-0.5 rounded-full">
            Dellivery NDR Rescue
          </span>
        </div>
        <nav className="flex gap-2">
          <button
            onClick={() => {
              setTab('ops');
              setSelectedAwb(null);
            }}
            className={`px-3.5 py-1.5 rounded-lg text-sm font-medium ${
              tab === 'ops' ? 'bg-white text-slate-900' : 'text-slate-300 hover:bg-slate-800'
            }`}
          >
            Ops Console
          </button>
          <button
            onClick={() => setTab('chat')}
            className={`px-3.5 py-1.5 rounded-lg text-sm font-medium ${
              tab === 'chat' ? 'bg-white text-slate-900' : 'text-slate-300 hover:bg-slate-800'
            }`}
          >
            Customer Chat
          </button>
        </nav>
      </header>

      <main className="max-w-6xl mx-auto p-6">
        <div className={tab === 'chat' ? '' : 'hidden'}>
          <CustomerChat />
        </div>
        {tab === 'ops' &&
          (selectedAwb ? (
            <ShipmentDetail awb={selectedAwb} onBack={() => setSelectedAwb(null)} />
          ) : (
            <OpsConsole onSelectAwb={(awb) => setSelectedAwb(awb)} />
          ))}
      </main>
    </div>
  );
}