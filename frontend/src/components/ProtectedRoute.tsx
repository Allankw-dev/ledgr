import { type ReactNode } from 'react';
import { Navigate } from 'react-router-dom';
import { useAuthStore } from '../store/authStore';
import { IdleTimeoutGuard } from './IdleTimeoutGuard';
import type { UserRole } from '../types';

interface ProtectedRouteProps {
  children: ReactNode;
  allowedRoles?: UserRole[];
}

// Note: this only prevents a logged-in user from *navigating* to a screen
// meant for a different role — it's a UX guard, not the actual security
// boundary. The real enforcement lives server-side: every backend endpoint
// checks the role and, for parents, filters by the student_guardians link
// table regardless of what the frontend does or doesn't render.
function fallbackPathFor(role: UserRole): string {
  if (role === 'PARENT') return '/parent/dashboard';
  if (role === 'TEACHER') return '/class-groups';
  return '/dashboard';
}

export function ProtectedRoute({ children, allowedRoles }: ProtectedRouteProps) {
  const { token, user, status } = useAuthStore();
  // On page load the access token is fetched from the sign-in cookie (api/session.ts). Wait for that rather than
  // sending someone who IS signed in to the login screen.
  if (status === 'checking') {
    return (
      <div role="status" className="flex min-h-screen items-center justify-center text-sm text-gray-500">
        Signing you in…
      </div>
    );
  }
  if (!token) return <Navigate to="/login" replace />;

  if (allowedRoles && user && !allowedRoles.includes(user.role)) {
    return <Navigate to={fallbackPathFor(user.role)} replace />;
  }

  return <IdleTimeoutGuard>{children}</IdleTimeoutGuard>;
}
