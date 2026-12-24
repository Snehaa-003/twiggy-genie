import { useState } from 'react';
import type { ToolTraceItem } from '../types/api';
import { friendlyToolLabel, friendlyToolStatus } from '../utils/format';

interface ToolActivityPanelProps {
  traces: ToolTraceItem[];
  debugMode?: boolean;
}

export function ToolActivityPanel({ traces, debugMode = false }: ToolActivityPanelProps) {
  const [expandedIndex, setExpandedIndex] = useState<number | null>(null);

  if (traces.length === 0) return null;

  return (
    <div style={{ width: '100%' }}>
      <div className="tool-pills" aria-label="Tool activity">
        {traces.map((trace, idx) => {
          const isOpen = expandedIndex === idx;
          const summaryObj = (trace.summary || {}) as Record<string, unknown>;
          const isRunning = summaryObj.state === 'running';
          const effectiveStatus: 'ok' | 'error' | 'blocked' =
            trace.tool_name === 'add_to_cart' && summaryObj.status === 'rejected'
              ? 'blocked'
              : trace.status;
          const statusLabel = isRunning ? 'In progress' : friendlyToolStatus(effectiveStatus);
          const actionLabel =
            trace.tool_name === 'add_to_cart' && effectiveStatus === 'blocked'
              ? 'Blocked unsafe/unavailable item'
              : friendlyToolLabel(trace.tool_name, isRunning);
          return (
            <button
              key={`${trace.tool_name}-${idx}`}
              type="button"
              className={`tool-pill ${isRunning ? 'running' : effectiveStatus}`}
              onClick={() => (debugMode ? setExpandedIndex(isOpen ? null : idx) : undefined)}
              aria-expanded={debugMode ? isOpen : undefined}
              title={debugMode ? `${trace.tool_name} (${trace.latency_ms}ms)` : statusLabel}
              style={{ cursor: debugMode ? 'pointer' : 'default' }}
            >
              <span>{actionLabel}</span>
              <span aria-hidden="true">·</span>
              <span>{statusLabel}</span>
              {debugMode && trace.latency_ms > 0 ? <span>· {trace.latency_ms}ms</span> : null}
            </button>
          );
        })}
      </div>

      {debugMode && expandedIndex !== null && traces[expandedIndex] && (
        <pre
          style={{
            marginTop: '0.4rem',
            padding: '0.6rem',
            borderRadius: '8px',
            background: '#1c1917',
            color: '#f5f5f4',
            fontSize: '0.75rem',
            overflowX: 'auto',
            maxWidth: '100%',
          }}
        >
          {JSON.stringify(
            {
              tool: traces[expandedIndex].tool_name,
              status: traces[expandedIndex].status,
              latency_ms: traces[expandedIndex].latency_ms,
              arguments: traces[expandedIndex].arguments,
              summary: traces[expandedIndex].summary,
            },
            null,
            2,
          )}
        </pre>
      )}
    </div>
  );
}
