import { useState } from 'react';
import { setStaffActive } from '../api/staff';
import { getErrorMessage } from '../api/client';

interface StaffSwitchProps {
  person: { id: string; full_name: string; is_active: boolean };
  onChanged: () => void;
  onError: (message: string | null) => void;
}

/** Switches one staff account off (after asking) or on. Admins only: the server refuses anyone else. */
export function StaffSwitch({ person, onChanged, onError }: StaffSwitchProps) {
  const [saving, setSaving] = useState(false);

  async function handleClick() {
    if (
      person.is_active &&
      !window.confirm(`Switch off ${person.full_name}'s account? They are signed out now and can't sign in until you switch it on again.`)
    ) {
      return;
    }
    setSaving(true);
    onError(null);
    try {
      await setStaffActive(person.id, !person.is_active);
      onChanged();
    } catch (err: unknown) {
      onError(getErrorMessage(err, 'Could not change this account. Try again.'));
    } finally {
      setSaving(false);
    }
  }

  return (
    <button
      type="button"
      onClick={handleClick}
      disabled={saving}
      aria-label={`Switch ${person.is_active ? 'off' : 'on'} ${person.full_name}'s account`}
      className={`shrink-0 text-xs border border-ink-200 rounded-full px-3 py-1 disabled:opacity-50 ${
        person.is_active ? 'text-clay-700 hover:bg-clay-100' : 'text-ink-900 hover:bg-ink-100'
      }`}
    >
      {saving ? 'Saving…' : person.is_active ? 'Switch off' : 'Switch on'}
    </button>
  );
}

export function SwitchedOffLabel() {
  return <span className="inline-flex items-center rounded-full bg-ink-100 text-ink-600 px-2 py-0.5 text-[11px] font-medium">Switched off</span>;
}
