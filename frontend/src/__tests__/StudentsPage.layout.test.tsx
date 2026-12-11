import { fireEvent, render, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { StudentsPage } from '../pages/StudentsPage';

vi.mock('../components/AppShell', () => ({ AppShell: ({ children }: { children: ReactNode }) => <div>{children}</div> }));
vi.mock('../components/StudentDetailsPanel', () => ({ StudentDetailsPanel: () => <div>Details panel</div> }));
vi.mock('../hooks/useSchoolSetup', () => ({
  useClasses: () => ({ classes: [{ id: 'g2', name: 'Grade 2' }], loading: false, refetch: () => {} }),
}));
vi.mock('../hooks/useStudents', () => ({
  useStudents: () => ({
    students: [
      { id: 's1', school_id: 'x', class_id: 'g2', admission_number: '2906', full_name: 'Britney Achieng', is_active: true, created_at: '' },
    ],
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
});
