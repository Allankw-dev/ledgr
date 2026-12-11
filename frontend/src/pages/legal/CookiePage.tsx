import { Link } from 'react-router-dom';
import { LegalLayout, H2, P, UL } from '../../components/legal/LegalLayout';

export function CookiePage() {
  return (
    <LegalLayout
      title="Cookie Policy"
      intro="Short version: Ledgr sets one cookie, only to keep you signed in, and has no advertising trackers. It counts page views anonymously and keeps a few things on your device so the app works."
    >
      <H2>1. What Ledgr keeps on your device</H2>
      <P>One cookie, strictly necessary for signing in:</P>
      <UL>
        <li><strong>ledgr_rt</strong>: keeps you signed in between visits. It is sent only to Ledgr&apos;s sign-in addresses, never to other sites, and the page itself cannot read it. It lasts up to 30 days after you last used Ledgr and is removed when you sign out.</li>
      </UL>
      <P>The rest is stored in your browser&apos;s local storage (similar to cookies, but not sent to the server with every request). All of it is strictly necessary or purely a display preference, so we do not ask for consent to use any of it.</P>
      <UL>
        <li><strong>ledgr-user</strong>: your name, role and school, so the app knows to sign you back in. It holds no password or sign-in key. Removed when you sign out.</li>
        <li><strong>Sidebar setting</strong>: whether you collapsed the side menu.</li>
        <li><strong>Notice dismissed</strong>: remembers that you closed the storage notice, so we do not show it again.</li>
        <li><strong>App files cache</strong>: a copy of the app&apos;s own pages and images so repeat visits load faster. It never holds your fee, invoice or payment data.</li>
      </UL>

      <H2>2. Third parties</H2>
      <UL>
        <li><strong>Google sign-in:</strong> only on the sign-in and sign-up pages, and only if your school has switched it on, Google&apos;s sign-in script loads and Google may set its own cookies under <em>its</em> privacy policy. You can avoid this by signing in with email or phone.</li>
        <li><strong>Error reports:</strong> if switched on, a report goes to our error-monitoring provider when the app crashes. It does not include cookies or your personal details.</li>
        <li><strong>Page-view statistics:</strong> Ledgr uses Vercel Web Analytics to count which pages are opened. It uses no cookies and no local storage, does not identify you or follow you to other websites, and never receives the part of an address after a "?" or "#". It is switched off for browsers that send Do Not Track or Global Privacy Control, and it does not run on pages that only handle one-time links.</li>
        <li><strong>Fonts:</strong> the app&apos;s fonts are part of the app. Nothing is requested from Google Fonts.</li>
      </UL>
      <P>There is no advertising and no tracking across other websites.</P>

      <H2>3. Controlling it</H2>
      <P>Signing out removes your session. You can also clear site data for Ledgr in your browser settings at any time; you will just need to sign in again. More about how we handle your data is in the <Link className="underline" to="/privacy">Privacy Policy</Link>.</P>

      <H2>4. If this changes</H2>
      <P>If Ledgr ever adds advertising, cookies or tracking that follows you, it will ask for your permission first and this page will be updated.</P>
    </LegalLayout>
  );
}
