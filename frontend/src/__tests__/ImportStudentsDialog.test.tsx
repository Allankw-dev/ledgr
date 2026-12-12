import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { importStudents, previewStudentImport, type StudentImportPreview } from '../api/studentImport';
import { ImportStudentsDialog } from '../components/ImportStudentsDialog';

vi.mock('../api/studentImport', () => ({
  downloadStudentTemplate: vi.fn(),
  previewStudentImport: vi.fn(),
  importStudents: vi.fn(),
}));

const good: StudentImportPreview = {
  can_import: true,
  student_count: 2,
  parents_to_link: 0,
  parents_to_invite: 1,
  opening_balance_count: 0,
  opening_balance_total: '0',
  new_grades: [],
  ignored_columns: [],
  error_count: 0,
  errors: [],
  warning_count: 0,
  warnings: [],
  sample: [
    { row: 2, admission_number: '0457', full_name: 'Amani Otieno', class_name: null, parent_name: null, parent_phone: null, opening_balance: '0' },
  ],
};
const saved = { students_added: 2, parents_linked: 0, parents_invited: 1, grades_added: 0, opening_balance_count: 0, opening_balance_total: '0' };

const onClose = vi.fn();
const onImported = vi.fn();

function choose(file = new File(['x'], 'students.xlsx')) {
  fireEvent.change(screen.getByLabelText('Excel file'), { target: { files: [file] } });
}
const importButton = () => screen.findByRole<HTMLButtonElement>('button', { name: 'Import 2 students' });

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(previewStudentImport).mockResolvedValue(good);
  vi.mocked(importStudents).mockResolvedValue(saved);
  render(<ImportStudentsDialog onClose={onClose} onImported={onImported} />);
});

describe('ImportStudentsDialog', () => {
  it('shows what was found and saves only after the person confirms', async () => {
    choose();
    const button = await importButton();
    expect(screen.getByText('Amani Otieno')).toBeTruthy();
    expect(importStudents).not.toHaveBeenCalled();

    fireEvent.click(button);
    expect(await screen.findByText('2 students added.')).toBeTruthy();
    expect(onImported).toHaveBeenCalledTimes(1);
  });

  it('lists each problem with its Excel row and offers no way to import', async () => {
    vi.mocked(previewStudentImport).mockResolvedValue({
      ...good,
      can_import: false,
      error_count: 1,
      errors: [{ row: 7, column: 'Parent phone', message: 'Not a valid mobile number.' }],
    });
    choose();
    expect(await screen.findByText(/Row 7, Parent phone/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Import/ })).toBeNull();
    expect(screen.getByRole('button', { name: 'Choose another file' })).toBeTruthy();
  });

  it('creates new grades only when the box is ticked', async () => {
    vi.mocked(previewStudentImport).mockResolvedValue({ ...good, new_grades: ['Grad 4'] });
    choose();
    const button = await importButton();
    expect(button.disabled).toBe(true);
    fireEvent.click(screen.getByRole('checkbox', { name: /Grad 4/ }));
    expect(button.disabled).toBe(false);
    fireEvent.click(button);
    await waitFor(() => expect(importStudents).toHaveBeenCalled());
    expect(vi.mocked(importStudents).mock.calls[0][1]).toMatchObject({ createGrades: true, balancesDue: undefined });
  });

  it('asks for a due date when there are opening balances, and sends it', async () => {
    vi.mocked(previewStudentImport).mockResolvedValue({ ...good, opening_balance_count: 1, opening_balance_total: '4500.50' });
    choose();
    const button = await importButton();
    expect(screen.getByText(/4,500\.50/)).toBeTruthy();
    const due = screen.getByLabelText('Opening balances are due on');
    fireEvent.change(due, { target: { value: '' } });
    expect(button.disabled).toBe(true);
    fireEvent.change(due, { target: { value: '2031-01-15' } });
    fireEvent.click(button);
    await waitFor(() => expect(importStudents).toHaveBeenCalled());
    expect(vi.mocked(importStudents).mock.calls[0][1].balancesDue).toBe('2031-01-15');
  });

  it('retries a failed save with the same key, so a lost reply cannot add the students twice', async () => {
    vi.mocked(importStudents).mockRejectedValueOnce(new Error('Network Error'));
    choose();
    fireEvent.click(await importButton());
    expect((await screen.findByRole('alert')).textContent).toContain('Network Error');
    fireEvent.click(await importButton());
    await screen.findByText('2 students added.');
    const [first, second] = vi.mocked(importStudents).mock.calls;
    expect(second[1].key).toBe(first[1].key);
  });

  it('cannot be closed while saving', async () => {
    let finish!: () => void;
    vi.mocked(importStudents).mockReturnValue(new Promise((resolve) => (finish = () => resolve(saved))));
    choose();
    fireEvent.click(await importButton());
    fireEvent.click(screen.getByRole('button', { name: 'Close dialog' }));
    expect(onClose).not.toHaveBeenCalled();
    finish();
    fireEvent.click(await screen.findByRole('button', { name: 'Done' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('refuses an oversized file without uploading it', () => {
    choose(new File([new Uint8Array(2 * 1024 * 1024 + 1)], 'big.xlsx'));
    expect(screen.getByRole('alert').textContent).toContain('over 2 MB');
    expect(previewStudentImport).not.toHaveBeenCalled();
  });
});
