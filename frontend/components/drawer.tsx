"use client";

import type { ComponentPropsWithoutRef } from "react";
import { useEffect, useId, useRef } from "react";

export function ConfirmDialog({ title, description, confirmLabel, onConfirm, onClose, busy = false }: {
  title: string;
  description: string;
  confirmLabel: string;
  onConfirm: () => void;
  onClose: () => void;
  busy?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    dialog.showModal();
    return () => dialog.close();
  }, []);

  return (
    <dialog ref={ref} className="confirm-dialog" aria-labelledby={`${id}-title`}
      onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}>
      <h2 id={`${id}-title`}>{title}</h2><p>{description}</p>
      <div className="dialog-actions">
        <button className="button secondary" onClick={onClose} disabled={busy}>Keep it</button>
        <button className="button danger" onClick={onConfirm} disabled={busy}>{busy ? "Deleting..." : confirmLabel}</button>
      </div>
    </dialog>
  );
}
