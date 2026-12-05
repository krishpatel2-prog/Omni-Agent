'use client';

import { useEffect, useState } from 'react';

interface GoogleStatus {
  connected: boolean;
  email: string | null;
  source: 'oauth' | 'env' | null;
  oauth_configured: boolean;
}

export default function AgentsPanel({ oauthBanner }: { oauthBanner?: string | null }) {
  const [status, setStatus] = useState<GoogleStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [disconnecting, setDisconnecting] = useState(false);

  const baseUrl = process.env.NEXT_PUBLIC_API_URL || 'http://127.0.0.1:8000';

  const fetchStatus = async () => {
    setLoading(true);
    try {
      const res = await fetch(`${baseUrl}/api/integrations/google/status`);
      if (res.ok) {
        setStatus(await res.json());
      }
    } catch (err) {
      console.error('Failed to load Google integration status:', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchStatus();
  }, []);

  const handleConnect = () => {
    window.location.href = `${baseUrl}/api/integrations/google/connect`;
  };

  const handleDisconnect = async () => {
    setDisconnecting(true);
    try {
      await fetch(`${baseUrl}/api/integrations/google/disconnect`, { method: 'DELETE' });
      await fetchStatus();
    } catch (err) {
      console.error('Failed to disconnect Google account:', err);
    } finally {
      setDisconnecting(false);
    }
  };

  return (
    <div className="flex-1 overflow-y-auto p-6 flex flex-col gap-6 chat-scrollbar">
      {oauthBanner === 'connected' && (
        <div className="px-4 py-3 rounded-xl bg-tertiary/10 border border-tertiary/30 text-tertiary text-sm flex items-center gap-2">
          <span className="material-symbols-outlined text-base">check_circle</span>
          Google account connected! Emails and calendar events will now use this account.
        </div>
      )}
      {(oauthBanner === 'error' || oauthBanner === 'no_refresh_token') && (
        <div className="px-4 py-3 rounded-xl bg-error/10 border border-error/30 text-error text-sm flex items-center gap-2">
          <span className="material-symbols-outlined text-base">error</span>
          Could not complete Google sign-in. Make sure the account is added as a Test User in Google Cloud Console and the callback URI is authorized.
        </div>
      )}

      {/* Google Workspace Integration Card */}
      <div className="rounded-xl bg-white/5 border border-white/10 p-5 flex flex-col gap-4">
        <div className="flex items-start justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-primary/15 border border-primary/30 flex items-center justify-center shrink-0">
              <span className="material-symbols-outlined text-primary">mail</span>
            </div>
            <div>
              <h3 className="text-base font-semibold text-on-surface">Google Workspace (Gmail &amp; Calendar)</h3>
              <p className="text-xs text-on-surface-variant">
                Sign in with any Google account so the agent sends emails from and adds calendar events to that account. No keys or tokens needed.
              </p>
            </div>
          </div>
          {status?.connected && (
            <span className="px-2.5 py-1 rounded-full text-[11px] font-medium bg-tertiary/15 text-tertiary border border-tertiary/30 shrink-0">
              Connected
            </span>
          )}
        </div>

        {loading ? (
          <div className="text-xs text-on-surface-variant/70">Checking connection status...</div>
        ) : (
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pt-2 border-t border-white/10">
            <div className="text-sm text-on-surface">
              {status?.connected ? (
                <div className="flex flex-col">
                  <span className="text-xs text-on-surface-variant">Active Account</span>
                  <span className="font-medium text-primary">{status.email || 'Connected Google Account'}</span>
                </div>
              ) : (
                <span className="text-xs text-on-surface-variant">No Google account connected yet.</span>
              )}
            </div>

            <div className="flex items-center gap-2">
              <button
                onClick={handleConnect}
                disabled={status ? !status.oauth_configured : false}
                className="px-4 py-2 rounded-lg text-xs font-semibold bg-primary text-on-primary hover:bg-primary-container transition-all cursor-pointer disabled:opacity-50"
              >
                {status?.connected ? 'Switch Account' : 'Connect Google Account'}
              </button>

              {status?.source === 'oauth' && (
                <button
                  onClick={handleDisconnect}
                  disabled={disconnecting}
                  className="px-3 py-2 rounded-lg text-xs font-semibold border border-error/40 text-error hover:bg-error/10 transition-all cursor-pointer disabled:opacity-50"
                >
                  {disconnecting ? 'Disconnecting...' : 'Disconnect'}
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Agent Capabilities Overview */}
      <div className="rounded-xl bg-white/5 border border-white/10 p-5 flex flex-col gap-3">
        <h3 className="text-sm font-semibold text-on-surface">Autonomous Capabilities</h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs text-on-surface-variant">
          <div className="p-3 rounded-lg bg-black/20 border border-white/5">
            <div className="font-medium text-on-surface mb-1">HITL Email &amp; Calendar</div>
            Previews drafts and event details for your approval before sending or scheduling.
          </div>
          <div className="p-3 rounded-lg bg-black/20 border border-white/5">
            <div className="font-medium text-on-surface mb-1">Web, Local &amp; Image Search</div>
            Researches live venues, weather, travel guides, and verified place/food photos.
          </div>
          <div className="p-3 rounded-lg bg-black/20 border border-white/5">
            <div className="font-medium text-on-surface mb-1">Smart Clarification</div>
            Asks follow-up questions only when critical details are missing, then replans.
          </div>
          <div className="p-3 rounded-lg bg-black/20 border border-white/5">
            <div className="font-medium text-on-surface mb-1">Neural Storage Memory</div>
            Automatically extracts and recalls durable preferences and contacts across chats.
          </div>
        </div>
      </div>
    </div>
  );
}
