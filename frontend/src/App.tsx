import { lazy, Suspense } from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { ProtectedRoute } from './components/ProtectedRoute';
import { LiveBackground } from './components/LiveBackground';
import { CookieNotice } from './components/CookieNotice';
import { PrivacyFriendlyAnalytics } from './components/PrivacyFriendlyAnalytics';
import { homePathFor } from './lib/homePath';
import { useAuthStore } from './store/authStore';

// Every page loads lazily, split into its own chunk — without this the
// whole app (every admin page, every parent page, all ~25 routes) shipped
// as one ~920KB bundle that had to be downloaded and parsed before even
// the login screen could render. Now a first visit only pulls the chunk
// for the route actually being hit; everything else loads on demand as
// the person navigates there.
const AgingPage = lazy(() => import('./pages/AgingPage').then((m) => ({ default: m.AgingPage })));
const PlatformPage = lazy(() => import('./pages/PlatformPage').then((m) => ({ default: m.PlatformPage })));
const AuthPage = lazy(() => import('./pages/AuthPage').then((m) => ({ default: m.AuthPage })));
const ForgotPasswordPage = lazy(() => import('./pages/ForgotPasswordPage').then((m) => ({ default: m.ForgotPasswordPage })));
const ResetPasswordPage = lazy(() => import('./pages/ResetPasswordPage').then((m) => ({ default: m.ResetPasswordPage })));
const ConfirmEmailPage = lazy(() => import('./pages/ConfirmEmailPage').then((m) => ({ default: m.ConfirmEmailPage })));
const DashboardPage = lazy(() => import('./pages/DashboardPage').then((m) => ({ default: m.DashboardPage })));
const StudentsPage = lazy(() => import('./pages/StudentsPage').then((m) => ({ default: m.StudentsPage })));
const ClassesPage = lazy(() => import('./pages/ClassesPage').then((m) => ({ default: m.ClassesPage })));
const InvoicesPage = lazy(() => import('./pages/InvoicesPage').then((m) => ({ default: m.InvoicesPage })));
const AssistantPage = lazy(() => import('./pages/AssistantPage').then((m) => ({ default: m.AssistantPage })));
const AnnouncementsPage = lazy(() => import('./pages/AnnouncementsPage').then((m) => ({ default: m.AnnouncementsPage })));
const MessagesPage = lazy(() => import('./pages/MessagesPage').then((m) => ({ default: m.MessagesPage })));
const AuditLogPage = lazy(() => import('./pages/AuditLogPage').then((m) => ({ default: m.AuditLogPage })));
const SecurityPage = lazy(() => import('./pages/SecurityPage').then((m) => ({ default: m.SecurityPage })));
const GuardianRequestsPage = lazy(() => import('./pages/GuardianRequestsPage').then((m) => ({ default: m.GuardianRequestsPage })));
const ParentDashboardPage = lazy(() => import('./pages/ParentDashboardPage').then((m) => ({ default: m.ParentDashboardPage })));
const ParentInvoicesPage = lazy(() => import('./pages/ParentInvoicesPage').then((m) => ({ default: m.ParentInvoicesPage })));
const ParentReceiptsPage = lazy(() => import('./pages/ParentReceiptsPage').then((m) => ({ default: m.ParentReceiptsPage })));
const ParentAssistantPage = lazy(() => import('./pages/ParentAssistantPage').then((m) => ({ default: m.ParentAssistantPage })));
const ParentProfilePage = lazy(() => import('./pages/ParentProfilePage').then((m) => ({ default: m.ParentProfilePage })));
const VerifyChildPage = lazy(() => import('./pages/VerifyChildPage').then((m) => ({ default: m.VerifyChildPage })));
const ClassGroupsPage = lazy(() => import('./pages/ClassGroupsPage').then((m) => ({ default: m.ClassGroupsPage })));
const ChatReportsPage = lazy(() => import('./pages/ChatReportsPage').then((m) => ({ default: m.ChatReportsPage })));
const DirectChatsPage = lazy(() => import('./pages/DirectChatsPage').then((m) => ({ default: m.DirectChatsPage })));
const ParentDirectChatsPage = lazy(() => import('./pages/ParentDirectChatsPage').then((m) => ({ default: m.ParentDirectChatsPage })));
const ParentClassGroupPage = lazy(() => import('./pages/ParentClassGroupPage').then((m) => ({ default: m.ParentClassGroupPage })));
const PrivacyPage = lazy(() => import('./pages/legal/PrivacyPage').then((m) => ({ default: m.PrivacyPage })));
const TermsPage = lazy(() => import('./pages/legal/TermsPage').then((m) => ({ default: m.TermsPage })));
const RefundPage = lazy(() => import('./pages/legal/RefundPage').then((m) => ({ default: m.RefundPage })));
const CookiePage = lazy(() => import('./pages/legal/CookiePage').then((m) => ({ default: m.CookiePage })));
const UnsubscribePage = lazy(() => import('./pages/UnsubscribePage').then((m) => ({ default: m.UnsubscribePage })));
const StaffPage = lazy(() => import('./pages/StaffPage').then((m) => ({ default: m.StaffPage })));
const TeachersPage = lazy(() => import('./pages/TeachersPage').then((m) => ({ default: m.TeachersPage })));

// The people who run one school. Not SUPER_ADMIN: the platform operator has no school, so the server refuses these
// screens' data to them and every one showed errors.
const STAFF_ROLES = ['SCHOOL_ADMIN', 'BURSAR'] as const;

/** The site's main address, which is also where the installed app opens: each person's own first screen. */
function HomeRedirect() {
  const role = useAuthStore((s) => s.user?.role);
  return <Navigate to={role ? homePathFor(role) : '/login'} replace />;
}

function RouteLoadingFallback() {
  return (
    <div className="min-h-dvh flex items-center justify-center">
      <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-emerald-700 to-cyan animate-pulse" />
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <LiveBackground />
      <Suspense fallback={<RouteLoadingFallback />}>
      <Routes>
        <Route path="/login" element={<AuthPage initialMode="login" />} />
        <Route path="/forgot-password" element={<ForgotPasswordPage />} />
        <Route path="/reset-password" element={<ResetPasswordPage />} />
        <Route path="/confirm-email" element={<ConfirmEmailPage />} />
        {/* Public: readable without an account. */}
        <Route path="/privacy" element={<PrivacyPage />} />
        <Route path="/terms" element={<TermsPage />} />
        <Route path="/refunds" element={<RefundPage />} />
        <Route path="/cookies" element={<CookiePage />} />
        <Route path="/unsubscribe" element={<UnsubscribePage />} />
        <Route path="/signup" element={<AuthPage initialMode="signup" />} />
        <Route
          path="/verify-child"
          element={
            <ProtectedRoute allowedRoles={['PARENT']}>
              <VerifyChildPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/dashboard"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <DashboardPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/aging"
          element={
            <ProtectedRoute allowedRoles={['SCHOOL_ADMIN', 'BURSAR']}>
              <AgingPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/platform"
          element={
            <ProtectedRoute allowedRoles={['SUPER_ADMIN']}>
              <PlatformPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/students"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <StudentsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/classes"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <ClassesPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/invoices"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <InvoicesPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/assistant"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <AssistantPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/messages"
          element={
            <ProtectedRoute allowedRoles={['SCHOOL_ADMIN', 'BURSAR']}>
              <MessagesPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/announcements"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <AnnouncementsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/audit-log"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <AuditLogPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/guardian-requests"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <GuardianRequestsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/security"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES, 'SUPER_ADMIN']}>
              <SecurityPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/teachers"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES]}>
              <TeachersPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/class-groups"
          element={
            <ProtectedRoute allowedRoles={[...STAFF_ROLES, 'TEACHER']}>
              <ClassGroupsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/staff"
          element={
            <ProtectedRoute allowedRoles={['SCHOOL_ADMIN']}>
              <StaffPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/chat-reports"
          element={
            <ProtectedRoute allowedRoles={['SCHOOL_ADMIN']}>
              <ChatReportsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/chats"
          element={
            <ProtectedRoute allowedRoles={['TEACHER']}>
              <DirectChatsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/parent/chats"
          element={
            <ProtectedRoute allowedRoles={['PARENT']}>
              <ParentDirectChatsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/parent/class-group"
          element={
            <ProtectedRoute allowedRoles={['PARENT']}>
              <ParentClassGroupPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/parent/dashboard"
          element={
            <ProtectedRoute allowedRoles={['PARENT']}>
              <ParentDashboardPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/parent/invoices"
          element={
            <ProtectedRoute allowedRoles={['PARENT']}>
              <ParentInvoicesPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/parent/receipts"
          element={
            <ProtectedRoute allowedRoles={['PARENT']}>
              <ParentReceiptsPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/parent/assistant"
          element={
            <ProtectedRoute allowedRoles={['PARENT']}>
              <ParentAssistantPage />
            </ProtectedRoute>
          }
        />
        <Route
          path="/parent/profile"
          element={
            <ProtectedRoute allowedRoles={['PARENT']}>
              <ParentProfilePage />
            </ProtectedRoute>
          }
        />
        <Route path="/" element={<HomeRedirect />} />
      </Routes>
      </Suspense>
      <CookieNotice />
      <PrivacyFriendlyAnalytics />
    </BrowserRouter>
  );
}
