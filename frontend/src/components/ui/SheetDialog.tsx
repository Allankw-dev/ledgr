import { type ReactNode, useEffect, useId, useRef } from 'react';
import { X } from 'lucide-react';
import { useFocusTrap } from '../../hooks/useFocusTrap';

interface SheetDialogProps {
  title: ReactNode;
  onClose: () => void;
  /** Size and layout of the panel; the frame adds the dialog behaviour. */
  panelClassName: string;
  children: ReactNode;
}

/**
 * The chat pop-ups' frame: a sheet that rises from the bottom on phones and sits in the middle on wider screens.
 * Like Modal, a screen reader is told a dialog opened and what it's called, focus moves into it and stays there,
 * Escape or a tap outside closes it, and focus goes back to what opened it.
 */
export function SheetDialog({ title, onClose, panelClassName, children }: SheetDialogProps) {
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  useFocusTrap(panelRef);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.key === 'Escape') onClose();
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  return (
    <div className="fixed inset-0 z-50 flex items-end sm:items-center justify-center p-4 bg-ink-950/60" onClick={onClose}>
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className={panelClassName}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 py-3 border-b border-ink-200">
          <h2 id={titleId} className="text-sm font-medium text-ink-900 flex items-center gap-2">
            {title}
          </h2>
          {/* p-1.5 makes the tap target 28 px; the icon alone was 16 px. */}
          <button type="button" onClick={onClose} aria-label="Close" className="-mr-1.5 p-1.5 rounded-md text-ink-400 hover:text-ink-900">
            <X className="w-4 h-4" strokeWidth={2} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}
