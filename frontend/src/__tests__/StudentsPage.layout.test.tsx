import { fireEvent, render, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { StudentsPage } from '../pages/StudentsPage';

vi.mock('../components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <div>{children}</div> }));
vi.mock('../components/StudentDetailsPanel', () => ({ StudentDetailsPanel: () => <div>Details panel</div> }));
const school = vi.hoisted(() => {
  const student = (id: string, class_id: string, admission_number: string, full_name: string) => ({
    id, school_id: 'x', class_id, admission_number, full_name, is_active: true, created_at: '',
  });
  const small = [student('s1', 'g2', '2906', 'Britney Achieng')];
  const large = Array.from({ length: 150 }, (_, i) => student(`b${i}`, i % 2 ? 'g2' : 'g3', String(i), `Kid ${i}`));
  return { small, large, students: small };
});
beforeEach(() => {
  school.students = school.small;
});
vi.mock('../hooks/useSchoolSetup', () => ({
  useClasses: () => ({ classes: [{ id: 'g2', name: 'Grade 2' }, { id: 'g3', name: 'Grade 3' }], loading: false, refetch: () => {} }),
}));
vi.mock('../hooks/useStudents', () => ({
  useStudents: () => ({
    students: school.students,
    loading: false,
    error: null,
    refetch: () => {},
  }),
}));

function renderPage() {
  render(
    <MemoryRouter>
      <StudentsPage />
    </MemoryRouter>,
  );
}

describe('StudentsPage layout', () => {
  it('gives phones a card per student with every action, alongside the table for wider screens', () => {
    renderPage();
    const card = document.querySelector<HTMLElement>('li[data-student-row="s1"]')!;
    const row = document.querySelector<HTMLElement>('tr[data-student-row="s1"]')!;
    expect(card.closest('ul')!.className).toContain('md:hidden');
    expect(row.closest('div')!.className).toContain('hidden md:block');

    for (const name of [/Details/, /Edit/, /Link parent/, /Remove/]) {
      expect(within(card).getByRole('button', { name })).toBeTruthy();
    }
    expect(within(card).getByRole('combobox', { name: 'Class for Britney Achieng' })).toBeTruthy();
    expect(within(card).getByText('Adm. no. 2906')).toBeTruthy();
  });

  it('opens a student\'s details inside their card', () => {
    renderPage();
    const card = document.querySelector<HTMLElement>('li[data-student-row="s1"]')!;
    fireEvent.click(within(card).getByRole('button', { name: /Details/ }));
    expect(within(card).getByText('Details panel')).toBeTruthy();
  });

  it('has no ruled-paper background, whose fixed 36 px lines ran through rows of other heights', () => {
    renderPage();
    expect(document.querySelector('.ledger-lines')).toBeNull();
  });

  it('starts with the grades folded in a large school, and opens the one that is tapped', () => {
    school.students = school.large;
    renderPage();
    expect(document.querySelectorAll('tr[data-student-row]')).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: /Grade 3.*75 students/ }));
    expect(document.querySelectorAll('tr[data-student-row]')).toHaveLength(75);
  });

  it('draws only the first matches of a broad search, and says so', () => {
    school.students = school.large;
    renderPage();
    const search = document.querySelector<HTMLInputElement>('input[type="search"]')!;
    fireEvent.change(search, { target: { value: 'kid' } });
    expect(document.querySelectorAll('tr[data-student-row]')).toHaveLength(30);
    expect(screen.getByText(/first 30 of 150 matches/)).toBeTruthy();
    fireEvent.change(search, { target: { value: 'kid 149' } });
    expect(document.querySelectorAll('tr[data-student-row]')).toHaveLength(1);
    expect(screen.queryByText(/first 30/)).toBeNull();
  });
});
