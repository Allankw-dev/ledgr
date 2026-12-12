import { useState, type FormEvent } from 'react';
import { Button } from './ui/Button';
import { TextField } from './ui/TextField';
import { createInvoice } from '../api/school';
import { getErrorMessage } from '../api/client';
import type { InvoiceListItem } from '../types';

interface ReplaceInvoiceFormProps {
  voided: InvoiceListItem;
  onSuccess: () => void;
  onCancel: () => void;
}

/** Bills a student again for a term whose invoice was voided. */
export function ReplaceInvoiceForm({ voided, onSuccess, onCancel }: ReplaceInvoiceFormProps) {
  const [dueDate, setDueDate] = useState(voided.due_date.slice(0, 10));
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    if (!dueDate) {
      setError('Pick a due date for the new invoice.');
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await createInvoice({ student_id: voided.student_id, term_id: voided.term_id, due_date: new Date(dueDate).toISOString() });
      onSuccess();
    } catch (err: unknown) {
      setError(getErrorMessage(err, 'Could not create the new invoice. Try again.'));
      setSubmitting(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="flex flex-col gap-4" noValidate>
      <p className="text-sm text-ink-700">
        The new invoice uses the fees set up for this term now, so correct those first if they were the problem. The voided one
        stays on record.
      </p>
      <TextField label="Due date" type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} required />

      {error && (
        <p role="alert" className="text-sm text-clay-700 bg-clay-100 rounded-md px-3 py-2">
          {error}
        </p>
      )}

      <div className="flex justify-end gap-2 mt-2">
        <Button type="button" variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" disabled={submitting}>
          {submitting ? 'Creating…' : 'Create new invoice'}
        </Button>
      </div>
    </form>
  );
}
