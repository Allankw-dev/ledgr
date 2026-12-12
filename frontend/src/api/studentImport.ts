import { apiClient } from './client';

/** Row and column as Excel shows them. Row 0 means the file as a whole. */
export interface ImportIssue {
  row: number;
  column: string;
  message: string;
}

export interface StudentImportPreview {
  can_import: boolean;
  student_count: number;
  parents_to_link: number;
  parents_to_invite: number;
  opening_balance_count: number;
  opening_balance_total: string;
  new_grades: string[];
  ignored_columns: string[];
  error_count: number;
  errors: ImportIssue[];
  warning_count: number;
  warnings: ImportIssue[];
  sample: {
    row: number;
    admission_number: string;
    full_name: string;
    class_name: string | null;
    parent_name: string | null;
    parent_phone: string | null;
    opening_balance: string;
  }[];
}

export interface StudentImportResult {
  students_added: number;
  parents_linked: number;
  parents_invited: number;
  grades_added: number;
  opening_balance_count: number;
  opening_balance_total: string;
}

const MULTIPART = { 'Content-Type': 'multipart/form-data' };

export async function downloadStudentTemplate(): Promise<Blob> {
  const { data } = await apiClient.get<Blob>('/api/students/import/template', { responseType: 'blob' });
  return data;
}

/** Checks a file without saving anything. */
export async function previewStudentImport(file: File): Promise<StudentImportPreview> {
  const form = new FormData();
  form.append('file', file);
  const { data } = await apiClient.post<StudentImportPreview>('/api/students/import/preview/upload', form, { headers: MULTIPART });
  return data;
}

/** Saves every student in the file, or none. Reusing `key` after a lost reply returns the first answer. */
export async function importStudents(
  file: File,
  options: { balancesDue?: string; createGrades: boolean; key: string },
): Promise<StudentImportResult> {
  const form = new FormData();
  form.append('file', file);
  form.append('create_grades', String(options.createGrades));
  if (options.balancesDue) form.append('balances_due', options.balancesDue);
  const { data } = await apiClient.post<StudentImportResult>('/api/students/import/upload', form, {
    headers: { ...MULTIPART, 'Idempotency-Key': options.key },
  });
  return data;
}
