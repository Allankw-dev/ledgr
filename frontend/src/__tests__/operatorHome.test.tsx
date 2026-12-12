import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AuthUser, UserRole } from '../types';

// The real router, guards and menu, with the screens themselves replaced by a label.
vi.mock('../pages/PlatformPage', () => ({ PlatformPage: () => <h1>Platform screen</h1> }));
vi.mock('../pages/DashboardPage', () => ({ DashboardPage: () => <h1>School dashboard</h1> }));
vi.mock('../pages/ParentDashboardPage', () => ({ ParentDashboardPage: () => <h1>Parent dashboard</h1> }));
vi.mock('../pages/ClassGroupsPage', () => ({ ClassGroupsPage: () => <h1>Class groups screen</h1> }));
vi.mock('../pages/AuthPage', () => ({ AuthPage: () => <h1>Sign in screen</h1> }));
vi.mock('../components/FingerprintSettings', () => ({ FingerprintSettings: () => null }));
vi.mock('../api/auth', () => ({ get2FAStatus: vi.fn(), setup2FA: vi.fn(), enable2FA: vi.fn(), disable2FA: vi.fn() }));
vi.mock('../api/subscription', () => ({ getMySubscription: vi.fn() }));
vi.mock('../hooks/useUnreadNotifications', () => ({
  useUnreadNotifications: () => ({
    total: 0, unreadMessages: 0, unreadClassGroups: 0, unreadMentions: 0, unreadDirect: 0, openChatReports: 0,
    mentions: [], mentionsLoaded: true, mentionsFailed: false, loadMentions: vi.fn(), markSeen: vi.fn(),
  }),
}));

import App from '../App';
import '../pages/SecurityPage'; // the one real screen here: loaded up front so the test never waits on a slow first import
import { get2FAStatus } from '../api/auth';
import { getMySubscription } from '../api/subscription';
import { useAuthStore } from '../store/authStore';

function openAs(role: UserRole | null, path: string) {
  if (role) useAuthStore.getState().setSession('t', { id: 'u1', email: 'a@x.test', full_name: 'Allan', role, school_id: null } as AuthUser);
  else useAuthStore.getState().clearLocal();
  window.history.replaceState(null, '', path);
  render(<App />);
}

beforeEach(() => {
  vi.mocked(get2FAStatus).mockResolvedValue({ enabled: true });
  vi.mocked(getMySubscription).mockRejectedValue(new Error('no school'));
});
afterEach(() => useAuthStore.getState().clearLocal());

describe('where each person lands', () => {
  it.each<[UserRole | null, string]>([
    ['SUPER_ADMIN', 'Platform screen'],
    ['SCHOOL_ADMIN', 'School dashboard'],
    ['BURSAR', 'School dashboard'],
    ['TEACHER', 'Class groups screen'],
    ['PARENT', 'Parent dashboard'],
    [null, 'Sign in screen'],
  ])('the main address takes %s to: %s', async (role, screenName) => {
    openAs(role, '/');
    await screen.findByText(screenName);
  });

  it.each(['/dashboard', '/students', '/invoices', '/aging', '/audit-log', '/teachers'])(
    'the platform operator opening %s, a school screen, is taken to their own',
    async (path) => {
      openAs('SUPER_ADMIN', path);
      await screen.findByText('Platform screen');
    },
  );

  it('the operator can open Security, with a way back and no school menu', async () => {
    openAs('SUPER_ADMIN', '/security');
    await screen.findByText(/Two-factor authentication is on/);
    expect(screen.getAllByRole('link', { name: /Schools/ }).every((a) => a.getAttribute('href') === '/platform')).toBe(true);
    expect(screen.queryByRole('link', { name: 'Students' })).toBeNull();
    expect(screen.queryByPlaceholderText(/Search students/)).toBeNull();
    await waitFor(() => expect(getMySubscription).not.toHaveBeenCalled());
  });
});
