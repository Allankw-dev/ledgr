import { useEffect, useRef, useState } from 'react';
import { Modal } from './ui/Modal';
import { Button } from './ui/Button';
import { ListSkeleton } from './ui/Skeleton';
import { TextField } from './ui/TextField';
import { listRemovedStudents, reactivateStudent } from '../api/school';
import { getErrorMessage } from '../api/client';
import type { SchoolClass, Student } from '../types';

interface RemovedStudentsDialogProps {
  classes: SchoolClass[];
  onRestored: (student: Student) => void;
  onClose: () => void;
}

/** Students who were removed, with a button to bring each one back. */
export function RemovedStudentsDialog({ classes, onRestored, onClose }: RemovedStudentsDialogProps) {
  const [query, setQuery] = useState('');
  const [students, setStudents] = useState<Student[]>([]);
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [restoringId, setRestoringId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const latest = useRef(0);

  async function load(nextPage: number, q: string) {
    const request = ++latest.current; // an answer to an older search must not replace a newer one's
    setLoading(true);
    setError(null);
    try {
      const data = await listRemovedStudents(nextPage, q);
      if (request !== latest.current) return;
      setStudents((prev) => (nextPage === 1 ? data.items : [...prev, ...data.items]));
      setPage(nextPage);
      setHasMore(data.meta.has_more);
    } catch (err: unknown) {
      if (request === latest.current) setError(getErrorMessage(err, 'Could not load removed students. Try again.'));
    } finally {
      if (request === latest.current) setLoading(false);
    }
  }

  useEffect(() => {
    const timer = setTimeout(() => load(1, query.trim()), query ? 300 : 0);
    return () => clearTimeout(timer);
  }, [query]);

  async function handleRestore(student: Student) {
    setRestoringId(student.id);
    setError(null);
    try {
      const restored = await reactivateStudent(student.id);
      setStudents((prev) => prev.filter((s) => s.id !== student.id));
      onRestored(restored);
    } catch (err: unknown) {
      setError(getErrorMessage(err, 'Could not restore this student. Try again.'));
    } finally {
      setRestoringId(null);
    }
  }

  const gradeName = (id: string | null) => classes.find((c) => c.id === id)?.name ?? 'No grade';

  return (
    <Modal title="Removed students" onClose={onClose}>
      <div className="flex flex-col gap-4">
        <p className="text-sm text-ink-700">
          Restoring a student puts them back in their grade, with the same parents, invoices and payments.
        </p>
        <TextField label="Search" placeholder="Name or admission number" value={query} onChange={(e) => setQuery(e.target.value)} />

        {error && (
          <p role="alert" className="text-sm text-clay-700 bg-clay-100 rounded-md px-3 py-2">
            {error}
          </p>
        )}

        {loading && students.length === 0 ? (
          <ListSkeleton rows={3} />
        ) : students.length === 0 ? (
          !error && <p className="text-sm text-ink-600 py-4 text-center">{query.trim() ? 'No removed student matches.' : 'Nobody has been removed.'}</p>
        ) : (
          <ul className="divide-y divide-ink-100">
            {students.map((s) => (
              <li key={s.id} className="py-3 flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <p className="text-sm font-medium text-ink-900 break-words">{s.full_name}</p>
                  <p className="text-xs text-ink-600">
                    <span className="figure">{s.admission_number}</span> · {gradeName(s.class_id)}
                  </p>
                </div>
                <Button
                  variant="secondary"
                  onClick={() => handleRestore(s)}
                  disabled={restoringId !== null}
                  aria-label={`Restore ${s.full_name}`}
                  className="shrink-0 text-xs px-3 py-1.5"
                >
                  {restoringId === s.id ? 'Restoring…' : 'Restore'}
                </Button>
              </li>
            ))}
          </ul>
        )}

        {hasMore && (
          <Button variant="secondary" onClick={() => load(page + 1, query.trim())} disabled={loading}>
            {loading ? 'Loading…' : 'Show more'}
          </Button>
        )}
      </div>
    </Modal>
  );
}
