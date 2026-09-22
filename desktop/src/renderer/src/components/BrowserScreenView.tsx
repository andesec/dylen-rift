import React, { useState } from 'react';
import { Globe, Cursor as MousePointer, ShieldCheck, ArrowsClockwise as RefreshCw, Monitor } from '@phosphor-icons/react';

export const BrowserScreenView: React.FC = () => {
  const [currentUrl, setCurrentUrl] = useState('http://localhost:3000');
  const [clickMarker, setClickMarker] = useState<{ x: number; y: number } | null>({ x: 320, y: 180 });

  return (
    <div className="flex-1 flex flex-col h-full bg-background p-6 overflow-y-auto">
      <div className="max-w-5xl mx-auto w-full space-y-4">
        {/* URL Bar & Controls */}
        <div className="flex items-center justify-between bg-surface border border-border p-2.5 rounded-xl">
          <div className="flex items-center space-x-2 flex-1 mr-4">
            <Globe className="w-4 h-4 text-accent flex-shrink-0" />
            <input
              type="text"
              value={currentUrl}
              onChange={(e) => setCurrentUrl(e.target.value)}
              className="bg-background/80 border border-border/80 rounded-lg px-3 py-1.5 text-xs text-gray-200 font-mono w-full outline-none focus:border-accent"
            />
          </div>
          <div className="flex items-center space-x-2 text-xs">
            <span className="flex items-center space-x-1 text-success text-[11px] bg-success/10 px-2 py-1 rounded">
              <ShieldCheck className="w-3.5 h-3.5" />
              <span>In Scope</span>
            </span>
            <button className="p-1.5 bg-surface-hover hover:bg-border rounded text-gray-300 transition-colors">
              <RefreshCw className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>

        {/* Live Viewport Area */}
        <div className="relative aspect-video w-full bg-surface border border-border rounded-2xl overflow-hidden shadow-2xl flex items-center justify-center group">
          {/* Simulated Browser Viewport */}
          <div className="w-full h-full bg-gradient-to-b from-gray-900 to-black p-8 flex flex-col justify-between">
            <div className="border border-border/60 rounded-lg p-4 bg-surface/40 max-w-md">
              <div className="text-xs text-gray-200 mb-1">Target Application: OWASP Juice Shop</div>
              <div className="text-[11px] text-gray-400">Testing Login Bypass vulnerability via SQL Injection payload.</div>
            </div>

            {/* Click overlay marker */}
            {clickMarker && (
              <div
                className="absolute w-8 h-8 rounded-full border-2 border-accent bg-accent/30 -translate-x-1/2 -translate-y-1/2 animate-ping pointer-events-none"
                style={{ left: `${clickMarker.x}px`, top: `${clickMarker.y}px` }}
              />
            )}
            {clickMarker && (
              <div
                className="absolute flex items-center space-x-1 bg-accent text-white px-2 py-0.5 rounded text-[10px] font-mono pointer-events-none shadow-lg -translate-x-1/2"
                style={{ left: `${clickMarker.x}px`, top: `${clickMarker.y + 16}px` }}
              >
                <MousePointer className="w-3 h-3" />
                <span>Click ({clickMarker.x}, {clickMarker.y})</span>
              </div>
            )}

            <div className="flex justify-between items-center text-[11px] text-gray-500 font-mono">
              <span className="flex items-center space-x-1">
                <Monitor className="w-3.5 h-3.5 text-accent" />
                <span>Playwright Headless Stream • 1280x720</span>
              </span>
              <span>Coordinates: ScopeGate Verified</span>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
