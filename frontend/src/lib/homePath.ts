import type { UserRole } from '../types';

/** The screen each role starts on: after sign-in, at the site's main address, and when a page isn't theirs. */
export function homePathFor(role: UserRole): string {
  switch (role) {
    case 'PARENT':
      return '/parent/dashboard';
    case 'TEACHER':
      return '/class-groups';
    case 'SUPER_ADMIN':
      return '/platform'; // belongs to no school, so the school screens have nothing to show them
    default:
      return '/dashboard';
  }
}
