import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { Mail, Plus, Send, UserCog } from 'lucide-react';
import { AppShell } from '../components/AppShell';
import { StaffSwitch, SwitchedOffLabel } from '../components/StaffSwitch';
import { Button } from '../components/ui/Button';
import { SelectField } from '../components/ui/SelectField';
import { ListSkeleton } from '../components/ui/Skeleton';
import { TextField } from '../components/ui/TextField';
import { createStaff, listStaff, resendStaffInvite } from '../api/staff';
import { getErrorMessage } from '../api/client';
import { useAuthStore } from '../store/authStore';
import type { StaffAccount } from '../types';

type OfficeRole = 'BURSAR' | 'SCHOOL_ADMIN';
const ROLE_LABEL: Record<StaffAccount['role'], string> = { SCHOOL_ADMIN: 'School admin', BURSAR: 'Bursar', TEACHER: 'Teacher' };

function lastSeen(person: StaffAccount): string {
  if (!person.last_login_at) return 'Has not signed in yet';
  return `Last signed in ${new Date(person.last_login_at).toLocaleDateString('en-KE', { day: 'numeric', month: 'short', year: 'numeric' })}`;
}

/** The school's admins and bursars. School admins only. */
export function StaffPage() {
  const myId = useAuthStore((s) => s.user?.id);
  const [staff, setStaff] = useState<StaffAccount[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [invited, setInvited] = useState<{ name: string; sent: boolean } | null>(null);
  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState('');
  const [role, setRole] = useState<OfficeRole>('BURSAR');
  const [submitting, setSubmitting] = useState(false);
  const [resendingId, setResendingId] = useState<string | null>(null);

  const refetch = useCallback(() => {
    listStaff()
      .then(setStaff)
      .catch((err: unknown) => setError(getErrorMessage(err, 'Could not load staff accounts. Try again.')))
      .finally(() => setLoading(false));
  }, []);
  useEffect(refetch, [refetch]);

  const showInvited = (person: StaffAccount) => setInvited({ name: person.full_name, sent: Boolean(person.invite_channels?.length) });

  async function handleAdd(e: FormEvent) {
    e.preventDefault();
    if (role === 'SCHOOL_ADMIN' && !window.confirm(`Make ${fullName.trim()} a school admin? They can do everything you can, including switching off your account.`)) return;
    setSubmitting(true);
    setError(null);
    setInvited(null);
    try {
      showInvited(await createStaff({ full_name: fullName.trim(), email: email.trim(), role }));
      setFullName('');
      setEmail('');
      setRole('BURSAR');
      refetch();
    } catch (err: unknown) {
      setError(getErrorMessage(err, 'Could not add this person. Check the details and try again.'));
    } finally {
      setSubmitting(false);
    }
  }

  async function handleResend(person: StaffAccount) {
    setResendingId(person.id);
    setError(null);
    setInvited(null);
    try {
      showInvited(await resendStaffInvite(person.id));
    } catch (err: unknown) {
      setError(getErrorMessage(err, 'Could not send the link again. Try again later.'));
    } finally {
      setResendingId(null);
    }
  }

  return (
    <AppShell>
      <div className="max-w-3xl mx-auto px-4 sm:px-8 py-6 sm:py-8">
        <div className="mb-6">
          <h1 className="font-display text-2xl text-ink-900 font-medium flex items-center gap-2">
            <UserCog className="w-5 h-5" strokeWidth={1.75} />
            Staff accounts
          </h1>
          <p className="text-sm text-ink-600 mt-1">
            Give each person in the office their own sign-in, so the audit log shows who did what. Teachers are added under Teachers.
          </p>
        </div>

        <form onSubmit={handleAdd} className="bg-panel border border-ink-200 rounded-lg p-6 mb-6 flex flex-col gap-4">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
            <TextField label="Full name" placeholder="e.g. Mary Atieno" value={fullName} onChange={(e) => setFullName(e.target.value)} />
            <TextField label="Email" type="email" placeholder="mary@example.com" value={email} onChange={(e) => setEmail(e.target.value)} />
            <SelectField
              label="Role"
              value={role}
              onChange={(e) => setRole(e.target.value as OfficeRole)}
              options={[
                { value: 'BURSAR', label: 'Bursar' },
                { value: 'SCHOOL_ADMIN', label: 'School admin' },
              ]}
            />
          </div>
          <p className="text-xs text-ink-600">
            A bursar handles students, fees and payments. A school admin can also manage staff accounts, teachers and chat reports. They
            get an email with a link to set their own password.
          </p>

          {error && (
            <div role="alert" className="bg-clay-100 text-clay-700 rounded-md px-4 py-3 text-sm">
              {error}
            </div>
          )}
          {invited && (
            <div
              role="status"
              className={`rounded-md px-4 py-3 text-sm flex items-center gap-2 ${invited.sent ? 'bg-emerald-100 text-emerald-700' : 'bg-amber-100 text-amber-700'}`}
            >
              <Mail className="w-4 h-4 shrink-0" strokeWidth={2} />
              {invited.sent
                ? `${invited.name} has been emailed a link to set their password. It works for 30 minutes.`
                : `${invited.name}'s account is ready, but the email couldn't be sent. Use “Resend link” to try again.`}
            </div>
          )}

          <Button type="submit" disabled={submitting || fullName.trim().length < 2 || !email.trim()} className="self-start flex items-center gap-2">
            <Plus className="w-4 h-4" strokeWidth={2} />
            {submitting ? 'Adding…' : 'Add staff account'}
          </Button>
        </form>

        <div className="bg-panel border border-ink-200 rounded-lg overflow-hidden">
          {loading ? (
            <ListSkeleton rows={3} className="p-5" />
          ) : (
            <ul className="divide-y divide-ink-100">
              {staff.map((person) => (
                <li key={person.id} className="px-5 py-4 flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-ink-900 flex flex-wrap items-center gap-2">
                      {person.full_name}
                      {person.id === myId && <span className="text-xs font-normal text-ink-600">(you)</span>}
                      {!person.is_active && <SwitchedOffLabel />}
                    </p>
                    <p className="text-xs text-ink-600 mt-0.5 break-words">
                      {ROLE_LABEL[person.role]} · {person.email}
                    </p>
                    <p className="text-xs text-ink-400 mt-0.5">{lastSeen(person)}</p>
                  </div>
                  {person.id !== myId && (
                    <div className="flex items-center gap-2">
                      {person.is_active && !person.last_login_at && (
                        <button
                          type="button"
                          onClick={() => handleResend(person)}
                          disabled={resendingId === person.id}
                          className="shrink-0 inline-flex items-center gap-1.5 text-xs text-ink-600 hover:text-ink-900 border border-ink-200 rounded-full px-3 py-1 disabled:opacity-50"
                        >
                          <Send className="w-3 h-3" strokeWidth={2} />
                          {resendingId === person.id ? 'Sending…' : 'Resend link'}
                        </button>
                      )}
                      <StaffSwitch person={person} onChanged={refetch} onError={setError} />
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </AppShell>
  );
}
