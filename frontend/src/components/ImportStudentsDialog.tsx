import { useRef, useState, type ChangeEvent, type ReactNode } from 'react';
import { Download, FileSpreadsheet } from 'lucide-react';
import { getErrorMessage } from '../api/client';
import {
  downloadStudentTemplate,
  importStudents,
  previewStudentImport,
  type ImportIssue,
  type StudentImportPreview,
  type StudentImportResult,
} from '../api/studentImport';
import { saveFile, XLSX_MIME } from '../lib/download';
import { pluralize } from './dx/format';
import { Button } from './ui/Button';
import { Modal } from './ui/Modal';
import { TextField } from './ui/TextField';

const MAX_FILE_MB = 2; // the server refuses anything larger
const money = new Intl.NumberFormat('en-KE', { style: 'currency', currency: 'KES' });

/** YYYY-MM-DD in the person's own time zone, as a date input wants it. */
function daysFromToday(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

interface ImportStudentsDialogProps {
  onClose: () => void;
  /** Called once the students are saved, so the list behind the dialog can reload. */
  onImported: () => void;
}

export function ImportStudentsDialog({ onClose, onImported }: ImportStudentsDialogProps) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<'template' | 'checking' | 'saving' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checked, setChecked] = useState<{ file: File; key: string; preview: StudentImportPreview } | null>(null);
  const [createGrades, setCreateGrades] = useState(false);
  const [balancesDue, setBalancesDue] = useState(() => daysFromToday(14));
  const [result, setResult] = useState<StudentImportResult | null>(null);

  async function run(step: NonNullable<typeof busy>, work: () => Promise<void>, fallback: string) {
    setBusy(step);
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(getErrorMessage(err, fallback));
    } finally {
      setBusy(null);
    }
  }

  const getTemplate = () =>
    run(
      'template',
      async () => saveFile(await downloadStudentTemplate(), 'ledgr-students-template.xlsx', XLSX_MIME),
      'Could not download the template. Try again.',
    );

  function handleFile(e: ChangeEvent<HTMLInputElement>) {
    const picked = e.target.files?.[0];
    e.target.value = ''; // so choosing the same, corrected file again is noticed
    if (!picked) return;
    setChecked(null);
    setCreateGrades(false);
    if (picked.size > MAX_FILE_MB * 1024 * 1024) {
      setError(`This file is over ${MAX_FILE_MB} MB. Split it into smaller files.`);
      return;
    }
    void run(
      'checking',
      async () => {
        // A copy in memory: what gets saved is what was checked, even if the file is edited in Excel meanwhile.
        const file = new File([await picked.arrayBuffer()], picked.name, { type: XLSX_MIME });
        setChecked({ file, key: crypto.randomUUID(), preview: await previewStudentImport(file) });
      },
      'Could not check this file. Try again.',
    );
  }

  function handleSave() {
    if (!checked) return;
    const { file, key, preview } = checked;
    void run(
      'saving',
      async () => {
        setResult(
          await importStudents(file, {
            key,
            createGrades,
            balancesDue: preview.opening_balance_count > 0 ? balancesDue : undefined,
          }),
        );
        onImported();
      },
      'Could not save the students. Try again.',
    );
  }

  // Closing while saving would hide whether it worked.
  const close = () => {
    if (busy !== 'saving') onClose();
  };

  if (result) {
    return (
      <Modal title="Students imported" onClose={onClose}>
        <div role="status" className="text-sm text-ink-900">
          <p className="font-medium">{pluralize(result.students_added, 'student')} added.</p>
          <ul className="mt-2 flex flex-col gap-1 text-ink-600">
            {result.grades_added > 0 && <li>{pluralize(result.grades_added, 'new grade')} created.</li>}
            {result.parents_linked > 0 && <li>{pluralize(result.parents_linked, 'child link', 'child links')} made to existing parent accounts.</li>}
            {result.parents_invited > 0 && (
              <li>{pluralize(result.parents_invited, 'parent contact')} saved. They are connected when they sign up with that phone number.</li>
            )}
            {result.opening_balance_count > 0 && (
              <li>
                {pluralize(result.opening_balance_count, 'opening balance')} recorded, {money.format(Number(result.opening_balance_total))} in total.
              </li>
            )}
          </ul>
        </div>
        <div className="flex justify-end mt-5">
          <Button onClick={onClose}>Done</Button>
        </div>
      </Modal>
    );
  }

  const preview = checked?.preview;
  const waitingForGrades = Boolean(preview?.new_grades.length) && !createGrades;
  const waitingForDate = Boolean(preview?.opening_balance_count) && !balancesDue;

  return (
    <>
      {/* Outside the dialog, which would otherwise put the keyboard focus on this invisible field when it opens. */}
      <input ref={input} type="file" accept=".xlsx" aria-label="Excel file" className="hidden" onChange={handleFile} />
      <Modal title="Import students from Excel" onClose={close}>
        <div className="flex flex-col gap-4">
          {!preview && (
            <ol className="flex flex-col gap-4 text-sm text-ink-600">
              <li>
                <p className="mb-2">
                  <span className="font-medium text-ink-900">1. Fill in the template.</span> Your own Excel list also works if it has the headings
                  “Admission number” and “Student name”.
                </p>
                <Button variant="secondary" onClick={getTemplate} disabled={busy !== null} className="flex items-center gap-2">
                  <Download className="w-4 h-4" />
                  {busy === 'template' ? 'Downloading…' : 'Download template'}
                </Button>
              </li>
              <li>
                <span className="font-medium text-ink-900">2. Choose the file.</span> Ledgr checks it first and shows you what it found. Nothing is
                saved until you confirm, and parents are not messaged.
              </li>
            </ol>
          )}

          {checked && preview && (
            <>
              <p className="flex items-center gap-2 text-sm text-ink-600 min-w-0">
                <FileSpreadsheet className="w-4 h-4 shrink-0" />
                <span className="truncate">{checked.file.name}</span>
              </p>
              {preview.can_import ? (
                <Summary preview={preview} />
              ) : (
                <IssueList
                  tone="bg-clay-100 text-clay-700"
                  title={`${pluralize(preview.error_count, 'problem')} to fix. Correct the file in Excel, save it, then choose it again.`}
                  issues={preview.errors}
                  total={preview.error_count}
                />
              )}
              {preview.warning_count > 0 && (
                <IssueList
                  tone="bg-amber-100 text-amber"
                  title={`${pluralize(preview.warning_count, 'thing')} to check. These don't stop the import.`}
                  issues={preview.warnings}
                  total={preview.warning_count}
                />
              )}
              {preview.ignored_columns.length > 0 && (
                <p className="text-xs text-ink-600">Columns not used: {preview.ignored_columns.join(', ')}.</p>
              )}
              {preview.can_import && preview.new_grades.length > 0 && (
                <label className="flex items-start gap-2 text-sm text-ink-900">
                  <input type="checkbox" className="mt-0.5" checked={createGrades} onChange={(e) => setCreateGrades(e.target.checked)} />
                  <span>
                    Create {pluralize(preview.new_grades.length, 'new grade')}: {preview.new_grades.join(', ')}
                  </span>
                </label>
              )}
              {preview.can_import && preview.opening_balance_count > 0 && (
                <TextField
                  label="Opening balances are due on"
                  type="date"
                  min={daysFromToday(1)}
                  value={balancesDue}
                  onChange={(e) => setBalancesDue(e.target.value)}
                />
              )}
            </>
          )}

          {error && (
            <p role="alert" className="text-sm text-clay-700 bg-clay-100 rounded-md px-3 py-2">
              {error}
            </p>
          )}

          <div className="flex flex-wrap justify-end gap-2">
            <Button variant={preview?.can_import ? 'secondary' : 'primary'} onClick={() => input.current?.click()} disabled={busy !== null}>
              {busy === 'checking' ? 'Checking…' : preview ? 'Choose another file' : 'Choose file'}
            </Button>
            {preview?.can_import && (
              <Button onClick={handleSave} disabled={busy !== null || waitingForGrades || waitingForDate}>
                {busy === 'saving' ? 'Saving…' : `Import ${pluralize(preview.student_count, 'student')}`}
              </Button>
            )}
          </div>
        </div>
      </Modal>
    </>
  );
}

function Summary({ preview }: { preview: StudentImportPreview }) {
  const facts: [string, ReactNode][] = [
    ['Students to add', preview.student_count],
    ['Parents who already have an account', preview.parents_to_link],
    ['Parent contacts to save', preview.parents_to_invite],
    ['Opening balances', `${preview.opening_balance_count} (${money.format(Number(preview.opening_balance_total))})`],
  ];
  return (
    <>
      <dl className="text-sm border border-ink-200 rounded-md divide-y divide-ink-200">
        {facts.map(([label, value]) => (
          <div key={label} className="flex justify-between gap-4 px-3 py-2">
            <dt className="text-ink-600">{label}</dt>
            <dd className="text-ink-900 font-medium text-right">{value}</dd>
          </div>
        ))}
      </dl>
      <div>
        <p className="text-xs font-medium text-ink-600 mb-1">First rows, as Ledgr read them</p>
        <ul className="text-xs text-ink-600 flex flex-col gap-1">
          {preview.sample.map((s) => (
            <li key={s.row}>
              <span className="text-ink-900">{s.full_name}</span> · {s.admission_number} · {s.class_name ?? 'No grade'}
              {s.parent_phone && ` · ${s.parent_name}, ${s.parent_phone}`}
              {Number(s.opening_balance) > 0 && ` · owes ${money.format(Number(s.opening_balance))}`}
            </li>
          ))}
        </ul>
      </div>
    </>
  );
}

function IssueList({ tone, title, issues, total }: { tone: string; title: string; issues: ImportIssue[]; total: number }) {
  return (
    <section className={`rounded-md px-3 py-2 text-sm ${tone}`}>
      <p className="font-medium">{title}</p>
      <ul className="mt-1.5 flex flex-col gap-1 max-h-48 overflow-y-auto">
        {issues.map((issue, i) => (
          <li key={i}>
            {issue.row > 0 && (
              <span className="font-medium">
                Row {issue.row}, {issue.column}:{' '}
              </span>
            )}
            {issue.message}
          </li>
        ))}
      </ul>
      {total > issues.length && <p className="mt-1.5 text-xs">Showing the first {issues.length}.</p>}
    </section>
  );
}
