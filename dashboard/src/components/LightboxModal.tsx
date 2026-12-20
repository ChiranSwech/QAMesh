import { useEffect } from "react";
import { ChevronLeft, ChevronRight, Download, ShieldAlert, ShieldCheck, X } from "lucide-react";
import type { ScreenshotGalleryItem } from "../api/types";

interface LightboxModalProps {
  items: ScreenshotGalleryItem[];
  activeIndex: number | null;
  onClose: () => void;
  onStep: (index: number) => void;
}

export function LightboxModal({ items, activeIndex, onClose, onStep }: LightboxModalProps) {
  const isOpen = activeIndex !== null && items[activeIndex] !== undefined;
  const current = isOpen && activeIndex !== null ? items[activeIndex] : null;

  useEffect(() => {
    if (!isOpen || activeIndex === null) {
      return;
    }
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        onClose();
      } else if (e.key === "ArrowLeft" && items.length > 1) {
        onStep((activeIndex - 1 + items.length) % items.length);
      } else if (e.key === "ArrowRight" && items.length > 1) {
        onStep((activeIndex + 1) % items.length);
      }
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [isOpen, activeIndex, items.length, onClose, onStep]);

  if (!current || activeIndex === null) {
    return null;
  }

  return (
    <div
      className="lightbox-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={current.title}
      onClick={(e) => {
        if (e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div className="lightbox-card">
        <div className="lightbox-header">
          <div className="lightbox-title-group">
            <span className="strong mono small">{current.title}</span>
            {current.sha256 && (
              <span className="pill mono">
                {current.integrityVerified === false ? (
                  <>
                    <ShieldAlert size={12} className="rose" /> Integrity Mismatch
                  </>
                ) : current.integrityVerified === true ? (
                  <>
                    <ShieldCheck size={12} className="emerald" /> Verified sha256:
                    {current.sha256.slice(0, 12)}
                  </>
                ) : (
                  <>
                    <ShieldAlert size={12} className="amber" /> Unverified sha256:
                    {current.sha256.slice(0, 12)}
                  </>
                )}
              </span>
            )}
          </div>
          <div className="lightbox-actions">
            {items.length > 1 && (
              <>
                <span className="mono small muted">
                  {activeIndex + 1} / {items.length}
                </span>
                <button
                  type="button"
                  className="ghost-btn compact-btn"
                  onClick={() => onStep((activeIndex - 1 + items.length) % items.length)}
                  aria-label="Previous screenshot"
                >
                  <ChevronLeft size={14} /> Prev
                </button>
                <button
                  type="button"
                  className="ghost-btn compact-btn"
                  onClick={() => onStep((activeIndex + 1) % items.length)}
                  aria-label="Next screenshot"
                >
                  Next <ChevronRight size={14} />
                </button>
              </>
            )}
            <a className="ghost-btn compact-btn" href={current.url} download>
              <Download size={13} /> Download
            </a>
            <button
              type="button"
              className="ghost-btn compact-btn"
              onClick={onClose}
              aria-label="Close lightbox"
            >
              <X size={14} /> Close
            </button>
          </div>
        </div>
        <div className="lightbox-body">
          <img src={current.url} alt={current.title} />
        </div>
      </div>
    </div>
  );
}
