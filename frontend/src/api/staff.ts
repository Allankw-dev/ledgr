import { apiClient } from './client';
import type { StaffAccount } from '../types';

export async function listStaff(): Promise<StaffAccount[]> {
  const { data } = await apiClient.get<StaffAccount[]>('/api/staff');
  return data;
}

export async function createStaff(payload: { full_name: string; email: string; role: 'BURSAR' | 'SCHOOL_ADMIN' }): Promise<StaffAccount> {
  const { data } = await apiClient.post<StaffAccount>('/api/staff', payload);
  return data;
}

export async function resendStaffInvite(userId: string): Promise<StaffAccount> {
  const { data } = await apiClient.post<StaffAccount>(`/api/staff/${userId}/resend-invite`);
  return data;
}

/** Works for teachers too. Switching off signs the person out everywhere at once. */
export async function setStaffActive(userId: string, active: boolean): Promise<StaffAccount> {
  const { data } = await apiClient.post<StaffAccount>(`/api/staff/${userId}/${active ? 'switch-on' : 'switch-off'}`);
  return data;
}
