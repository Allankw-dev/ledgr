import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { AxiosError, AxiosHeaders } from 'axios';
import { afterEach, beforeEach, expect, test, vi } from 'vitest';
import { useAuthStore } from '../store/authStore';
import type { InvoiceListItem, StaffAccount, Student, Teacher } from '../types';

const staffApi = vi.hoisted(() => ({ listStaff: vi.fn(), createStaff: vi.fn(), resendStaffInvite: vi.fn(), setStaffActive: vi.fn() }));
const teacherApi = vi.hoisted(() => ({ listTeachers: vi.fn(), createTeacher: vi.fn(), updateTeacherClasses: vi.fn(), resendTeacherInvite: vi.fn() }));
const schoolApi = vi.hoisted(() => ({ listRemovedStudents: vi.fn(), reactivateStudent: vi.fn(), createInvoice: vi.fn(), listClasses: vi.fn(), createTerm: vi.fn() }));

vi.mock('../api/staff', () => staffApi);
vi.mock('../api/teachers', () => teacherApi);
vi.mock('../api/school', async (original) => ({ ...(await original<typeof import('../api/school')>()), ...schoolApi }));
vi.mock('../components/AppShell', () => ({ AppShell: ({ children }: { children: React.ReactNode }) => <>{children}</> }));

import { StaffPage } from '../pages/StaffPage';
import { TeachersPage } from '../pages/TeachersPage';
import { RemovedStudentsDialog } from '../components/RemovedStudentsDialog';
import { ReplaceInvoiceForm } from '../components/ReplaceInvoiceForm';
import { AddTermForm } from '../components/AddTermForm';

const person = (over: Partial<StaffAccount>): StaffAccount => ({
  id: 'b1', full_name: 'Mary Atieno', email: 'mary@x.example', role: 'BURSAR', is_active: true, last_login_at: null,
  created_at: '2026-01-01T00:00:00Z', ...over,
});
const refusal = (status: number, detail: string) =>
  new AxiosError('Request failed', undefined, undefined, undefined, {
    status, statusText: '', headers: {}, config: { headers: new AxiosHeaders() }, data: { detail },
  });
const signIn = (role: 'SCHOOL_ADMIN' | 'BURSAR') =>
  useAuthStore.setState({ token: 't', status: 'ready', user: { id: 'me', email: 'me@x.example', role, school_id: 's', full_name: 'Head' } as never });

beforeEach(() => {
  vi.clearAllMocks();
  signIn('SCHOOL_ADMIN');
  schoolApi.listClasses.mockResolvedValue([]);
  vi.spyOn(window, 'confirm').mockReturnValue(true);
});
afterEach(cleanup);

test('adding a bursar says whether the email went out', async () => {
  staffApi.listStaff.mockResolvedValue([]);
  staffApi.createStaff.mockResolvedValueOnce(person({ invite_channels: ['email'] })).mockResolvedValueOnce(person({ invite_channels: [] }));
  render(<StaffPage />, { wrapper: MemoryRouter });
  const add = async () => {
    fireEvent.change(screen.getByLabelText('Full name'), { target: { value: ' Mary Atieno ' } });
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'mary@x.example' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add staff account' }));
  };
  await add();
  expect(await screen.findByText(/has been emailed a link/)).toBeTruthy();
  expect(staffApi.createStaff).toHaveBeenCalledWith({ full_name: 'Mary Atieno', email: 'mary@x.example', role: 'BURSAR' });
  expect(window.confirm).not.toHaveBeenCalled();
  await add();
  expect(await screen.findByText(/the email couldn't be sent/)).toBeTruthy();
});

test('making someone an admin asks first', async () => {
  staffApi.listStaff.mockResolvedValue([]);
  vi.mocked(window.confirm).mockReturnValue(false);
  render(<StaffPage />, { wrapper: MemoryRouter });
  fireEvent.change(screen.getByLabelText('Full name'), { target: { value: 'Deputy' } });
  fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'd@x.example' } });
  fireEvent.change(screen.getByLabelText('Role'), { target: { value: 'SCHOOL_ADMIN' } });
  fireEvent.click(screen.getByRole('button', { name: 'Add staff account' }));
  expect(window.confirm).toHaveBeenCalled();
  expect(staffApi.createStaff).not.toHaveBeenCalled();
});

test('staff can be switched off and on, but not yourself, and a refusal is shown', async () => {
  staffApi.listStaff.mockResolvedValue([
    person({ id: 'me', full_name: 'Head', role: 'SCHOOL_ADMIN' }),
    person({}),
    person({ id: 'b2', full_name: 'Old Bursar', is_active: false, last_login_at: '2026-02-03T09:00:00Z' }),
  ]);
  staffApi.setStaffActive.mockRejectedValueOnce(refusal(409, 'This is the only admin.')).mockResolvedValue(person({}));
  render(<StaffPage />, { wrapper: MemoryRouter });
  fireEvent.click(await screen.findByRole('button', { name: "Switch off Mary Atieno's account" }));
  expect(await screen.findByText('This is the only admin.')).toBeTruthy();
  expect(staffApi.setStaffActive).toHaveBeenLastCalledWith('b1', false);

  vi.mocked(window.confirm).mockClear();
  fireEvent.click(screen.getByRole('button', { name: "Switch on Old Bursar's account" }));
  await waitFor(() => expect(staffApi.setStaffActive).toHaveBeenLastCalledWith('b2', true));
  expect(window.confirm).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', { name: "Switch off Head's account" })).toBeNull();
  expect(screen.getAllByRole('button', { name: /Resend link/ })).toHaveLength(1); // only someone active who never signed in
  expect(screen.getByText('Switched off')).toBeTruthy();
});

test('only an admin sees the switch on the teachers page', async () => {
  const teacher: Teacher = { id: 't1', full_name: 'Grace', email: 'g@x.example', phone: null, is_active: true, created_at: '', class_ids: [], class_names: [] };
  teacherApi.listTeachers.mockResolvedValue([teacher, { ...teacher, id: 't2', full_name: 'Left', is_active: false }]);
  const { unmount } = render(<TeachersPage />, { wrapper: MemoryRouter });
  expect(await screen.findByRole('button', { name: "Switch off Grace's account" })).toBeTruthy();
  expect(screen.getByRole('button', { name: "Switch on Left's account" })).toBeTruthy();
  expect(screen.getAllByRole('button', { name: 'Resend invite' })).toHaveLength(1);
  unmount();
  signIn('BURSAR');
  render(<TeachersPage />, { wrapper: MemoryRouter });
  await screen.findByText('Grace');
  expect(screen.queryByRole('button', { name: /Switch o/ })).toBeNull();
});

test('a removed student is found by the server and restored, and a refusal keeps them listed', async () => {
  const kid: Student = { id: 's1', school_id: 's', class_id: 'c1', admission_number: 'A1', full_name: 'Amani', is_active: false, created_at: '' };
  schoolApi.listRemovedStudents.mockResolvedValue({ items: [kid], meta: { page: 1, page_size: 50, total: 1, has_more: false } });
  schoolApi.reactivateStudent.mockRejectedValueOnce(refusal(409, 'Admission number A1 is already used by Baraka.')).mockResolvedValueOnce({ ...kid, is_active: true });
  const onRestored = vi.fn();
  render(<RemovedStudentsDialog classes={[{ id: 'c1', school_id: 's', name: 'Grade 4' }]} onRestored={onRestored} onClose={() => {}} />);
  const row = (await screen.findByText('Amani')).closest('li')!;
  expect(within(row).getByText(/Grade 4/)).toBeTruthy();
  fireEvent.click(within(row).getByRole('button'));
  expect(await screen.findByText(/already used by Baraka/)).toBeTruthy();
  fireEvent.click(await screen.findByRole('button', { name: 'Restore Amani' }));
  await waitFor(() => expect(onRestored).toHaveBeenCalled());
  expect(screen.queryByText('Amani')).toBeNull();

  fireEvent.change(screen.getByLabelText('Search'), { target: { value: ' bar ' } });
  await waitFor(() => expect(schoolApi.listRemovedStudents).toHaveBeenLastCalledWith(1, 'bar'));
});

test('replacing a voided invoice bills the same student and term, and shows why it was refused', async () => {
  const voided = { id: 'i1', student_id: 's1', term_id: 't1', due_date: '2026-12-20T00:00:00Z' } as InvoiceListItem;
  schoolApi.createInvoice.mockRejectedValueOnce(refusal(422, 'No fee structure defined')).mockResolvedValueOnce(undefined);
  const onSuccess = vi.fn();
  render(<ReplaceInvoiceForm voided={voided} onSuccess={onSuccess} onCancel={() => {}} />);
  fireEvent.click(screen.getByRole('button', { name: 'Create new invoice' }));
  expect(await screen.findByText('No fee structure defined')).toBeTruthy();
  fireEvent.change(screen.getByLabelText('Due date'), { target: { value: '2027-01-15' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create new invoice' }));
  await waitFor(() => expect(onSuccess).toHaveBeenCalled());
  expect(schoolApi.createInvoice).toHaveBeenLastCalledWith({ student_id: 's1', term_id: 't1', due_date: '2027-01-15T00:00:00.000Z' });
});

test('a duplicate term says so', async () => {
  schoolApi.createTerm.mockRejectedValue(refusal(409, 'You already have a term called Term 1.'));
  render(<AddTermForm onSuccess={() => {}} onCancel={() => {}} />);
  fireEvent.change(screen.getByLabelText('Term name'), { target: { value: 'Term 1' } });
  fireEvent.change(screen.getByLabelText('Start date'), { target: { value: '2027-01-04' } });
  fireEvent.change(screen.getByLabelText('End date'), { target: { value: '2027-04-02' } });
  fireEvent.click(screen.getByRole('button', { name: 'Create term' }));
  expect(await screen.findByText('You already have a term called Term 1.')).toBeTruthy();
});
