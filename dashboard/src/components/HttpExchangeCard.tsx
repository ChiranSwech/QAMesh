import { useState } from "react";
import { Check, Copy, Terminal } from "lucide-react";
import type { HttpExchangeItem } from "../api/types";
import { formatDuration } from "../utils/chartData";
import { buildCurlCommand } from "../utils/domainParsers";

interface HttpExchangeCardProps {
  exchange: HttpExchangeItem;
}

export function HttpExchangeCard({ exchange }: HttpExchangeCardProps) {
  const [copied, setCopied] = useState(false);
  const [showCurl, setShowCurl] = useState(false);

  const method = (exchange.method || "GET").toUpperCase();
  const statusCode = Number(exchange.status_code ?? 0);
  const statusClass =
    statusCode >= 200 && statusCode < 300
      ? "badge-passed"
      : statusCode >= 400
        ? "badge-failed"
        : "badge-neutral";
  const curlCommand = buildCurlCommand(exchange);

  const copyCurl = async () => {
    try {
      await navigator.clipboard.writeText(curlCommand);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setShowCurl(true);
    }
  };

  const bodyPreview =
    typeof exchange.response_body === "string"
      ? exchange.response_body
      : exchange.response_body !== undefined && exchange.response_body !== null
        ? JSON.stringify(exchange.response_body, null, 2)
        : "(empty body)";

  return (
    <div className="http-card">
      <div className="http-bar">
        <span className="pill mono strong">{method}</span>
        <span className={`badge ${statusClass}`}>HTTP {statusCode || "?"}</span>
        {exchange.elapsed_ms != null && (
          <span className="mono small muted">{formatDuration(exchange.elapsed_ms)}</span>
        )}
        <span className="mono small wrap-break flex-1">{exchange.url}</span>
        <button
          className="ghost-btn compact-btn"
          type="button"
          onClick={() => setShowCurl((prev) => !prev)}
          title="Toggle generated cURL command"
        >
          <Terminal size={12} /> cURL
        </button>
        <button
          className="ghost-btn compact-btn"
          type="button"
          onClick={() => void copyCurl()}
          title="Copy cURL command to clipboard"
        >
          {copied ? <Check size={12} /> : <Copy size={12} />}
          {copied ? "Copied" : "Copy cURL"}
        </button>
      </div>

      {(exchange.request_traceparent || exchange.response_traceparent) && (
        <div className="metrics-pills">
          {exchange.request_traceparent && (
            <span className="pill mono">req traceparent: {exchange.request_traceparent}</span>
          )}
          {exchange.response_traceparent && (
            <span className="pill mono emerald">
              echoed traceparent: {exchange.response_traceparent}
            </span>
          )}
        </div>
      )}

      {showCurl && <pre className="code-block">{curlCommand}</pre>}

      <details>
        <summary className="small strong summary-toggle">Headers &amp; Response Body</summary>
        <div className="small muted detail-label">Request Headers</div>
        <pre className="code-block">{JSON.stringify(exchange.request_headers ?? {}, null, 2)}</pre>
        <div className="small muted detail-label">Response Headers</div>
        <pre className="code-block">{JSON.stringify(exchange.response_headers ?? {}, null, 2)}</pre>
        <div className="small muted detail-label">Response Body</div>
        <pre className="code-block">{bodyPreview}</pre>
      </details>
    </div>
  );
}
