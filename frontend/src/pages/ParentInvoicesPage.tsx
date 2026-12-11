import { PaymentStatusBanner } from '../components/PaymentStatusBanner';
import { usePaymentWatch } from '../hooks/usePaymentWatch';
import { ListSkeleton } from '../components/ui/Skeleton';
import { useState, Fragment } from 'react';
import { useSearchParams } from 'react-router-dom';
import { ChevronRight } from 'lucide-react';
import { ParentShell } from '../components/ParentShell';
import { StatusBadge } from '../components/ui/StatusBadge';
import { PayWithMpesa } from '../components/PayWithMpesa';
import { DownloadReceiptLink } from '../components/DownloadReceiptLink';
import { DownloadInvoicePdfLink } from '../components/DownloadInvoicePdfLink';
import { DownloadStatementLink } from '../components/DownloadStatementLink';
import { PaymentPlanCard } from '../components/PaymentPlanCard';
import { useMyChildren } from '../hooks/useMyChildren';
import { getMyProfile } from '../api/user';
import { useEffect } from 'react';

function formatCurrency(amount: number) {
  return new Intl.NumberFormat('en-KE', { style: 'currency', currency: 'KES', maximumFractionDigits: 0 }).format(amount);
}

export function ParentInvoicesPage() {
  const { children, loading, error, refetch } = useMyChildren();
  const [searchParams, setSearchParams] = useSearchParams();
  const [expandedInvoices, setExpandedInvoices] = useState<Set<string>>(new Set());
  const [phone, setPhone] = useState<string | null>(null);
  const { polling, received, watchingFor, receivedFor, watch: handlePaymentInitiated } = usePaymentWatch(children, refetch);

  const selectedChildId = searchParams.get('child');

  useEffect(() => {
    getMyProfile().then((profile) => setPhone(profile.phone)).catch(() => {});
  }, []);

  function toggleInvoice(id: string) {
    setExpandedInvoices((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  const visibleChildren = selectedChildId ? children.filter((c) => c.id === selectedChildId) : children;

  return (
    <ParentShell>
      <h1 className="font-display text-xl sm:text-2xl text-ink-900 font-medium mb-1">Invoices</h1>
      <p className="text-sm text-ink-600 mb-6">Every invoice, itemized, across your children.</p>

      {error && (
        <div role="alert" className="bg-clay-100 text-clay-700 rounded-md px-4 py-3 text-sm mb-6">
          {error}
        </div>
      )}

      <PaymentStatusBanner polling={polling} received={received} watchingFor={watchingFor} receivedFor={receivedFor} />

      {children.length > 1 && (
        <div className="flex gap-2 mb-5 flex-wrap">
          <button
            onClick={() => setSearchParams({})}
            className={`text-xs font-medium px-3 py-1.5 rounded-full border ${
              !selectedChildId ? 'bg-emerald-100 text-emerald-700 border-emerald-700' : 'border-ink-200 text-ink-600 hover:bg-ink-100'
            }`}
          >
            All children
          </button>
          {children.map((c) => (
            <button
              key={c.id}
              onClick={() => setSearchParams({ child: c.id })}
              className={`text-xs font-medium px-3 py-1.5 rounded-full border ${
                selectedChildId === c.id ? 'bg-emerald-100 text-emerald-700 border-emerald-700' : 'border-ink-200 text-ink-600 hover:bg-ink-100'
              }`}
            >
              {c.full_name}
            </button>
          ))}
        </div>
      )}

      {loading ? (
        <ListSkeleton rows={3} />
      ) : (
        <div className="flex flex-col gap-6">
          {visibleChildren.map((child) => (
            <div key={child.id} className="bg-panel border border-ink-200 rounded-lg overflow-hidden">
              <div className="px-4 sm:px-5 py-3 border-b border-ink-200 flex items-center justify-between gap-3">
                <h2 className="font-display text-base text-ink-900 font-medium">{child.full_name}</h2>
                <DownloadStatementLink studentId={child.id} />
              </div>

              {/* Phone layout: one card per invoice instead of a six-column table. */}
              <div className="md:hidden">
                {child.invoices.length === 0 ? (
                  <p className="px-4 py-6 text-sm text-ink-600">No invoices yet for this term.</p>
                ) : (
                  <ul className="divide-y divide-ink-200">
                    {child.invoices.map((inv) => {
                      const isExpanded = expandedInvoices.has(inv.id);
                      const balance = Number(inv.total_amount) - Number(inv.amount_paid);
                      const isUnpaid = inv.status !== 'PAID' && inv.status !== 'CANCELLED';
                      return (
                        <li key={inv.id}>
                          <button
                            onClick={() => toggleInvoice(inv.id)}
                            aria-expanded={isExpanded}
                            className="w-full flex items-start justify-between gap-3 px-4 py-3.5 text-left"
                          >
                            <div className="min-w-0">
                              <p className="flex items-center gap-1.5 text-sm font-medium text-ink-900">
                                <span className="text-ink-400 shrink-0">
                                  <ChevronRight className={`w-4 h-4 transition-transform duration-300 ${isExpanded ? 'rotate-90' : ''}`} />
                                </span>
                                Due {new Date(inv.due_date).toLocaleDateString('en-KE', { day: 'numeric', month: 'short', year: 'numeric' })}
                              </p>
                              <p className="figure text-xs text-ink-600 mt-1 pl-[22px]">
                                {formatCurrency(Number(inv.amount_paid))} of {formatCurrency(Number(inv.total_amount))} paid
                              </p>
                            </div>
                            <div className="flex flex-col items-end gap-1.5 shrink-0">
                              <span className="figure text-sm text-ink-900">{formatCurrency(Number(inv.total_amount))}</span>
                              <StatusBadge status={inv.status} hasActivePaymentPlan={inv.has_active_payment_plan} />
                            </div>
                          </button>

                          {isExpanded && (
                            <div className="expand-in px-4 pb-4 flex flex-col gap-3">
                              {inv.items.length > 0 && (
                                <ul className="flex flex-col gap-1.5 text-xs">
                                  {inv.items.map((item, i) => (
                                    <li key={i} className="flex items-baseline justify-between gap-3">
                                      <span className="text-ink-600 min-w-0 break-words">{item.name}</span>
                                      <span className="figure text-ink-900 whitespace-nowrap">{formatCurrency(Number(item.amount))}</span>
                                    </li>
                                  ))}
                                </ul>
                              )}
                              <div className="flex flex-wrap items-center gap-x-4 gap-y-2.5">
                                <DownloadInvoicePdfLink invoiceId={inv.id} />
                                {inv.payments.map((p) => (
                                  <DownloadReceiptLink key={p.id} paymentId={p.id} />
                                ))}
                                {isUnpaid && balance > 0 && (
                                  <PayWithMpesa invoiceId={inv.id} childName={children.length > 1 ? child.full_name : undefined} detail={`Invoice due ${new Date(inv.due_date).toLocaleDateString('en-KE', { day: 'numeric', month: 'short', year: 'numeric' })}`} balance={balance} defaultPhone={phone} onInitiated={handlePaymentInitiated} variant="secondary" className="ml-auto text-xs px-4 py-2.5 flex items-center gap-1.5 whitespace-nowrap" />
                                )}
                              </div>
                              {isUnpaid && balance > 0 && <PaymentPlanCard invoiceId={inv.id} />}
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>

              <div className="overflow-x-auto hidden md:block">
                {child.invoices.length === 0 ? (
                  <p className="px-5 py-6 text-sm text-ink-600">No invoices yet for this term.</p>
                ) : (
                  <table className="w-full text-sm">
                    <thead>
                      <tr className="text-left text-ink-600 whitespace-nowrap">
                        <th className="px-5 py-2 font-medium w-6"></th>
                        <th className="px-5 py-2 font-medium">Due date</th>
                        <th className="px-5 py-2 font-medium text-right">Total</th>
                        <th className="px-5 py-2 font-medium text-right">Paid</th>
                        <th className="px-5 py-2 font-medium">Status</th>
                        <th className="px-5 py-2 font-medium">Pay / Receipts</th>
                      </tr>
                    </thead>
                    <tbody>
                      {child.invoices.map((inv) => {
                        const isExpanded = expandedInvoices.has(inv.id);
                        const balance = Number(inv.total_amount) - Number(inv.amount_paid);
                        const isUnpaid = inv.status !== 'PAID' && inv.status !== 'CANCELLED';
                        return (
                          <Fragment key={inv.id}>
                            <tr
                              onClick={() => toggleInvoice(inv.id)}
                              className="text-ink-900 cursor-pointer hover:bg-ink-100/60 align-top"
                            >
                              <td className="pl-5 py-2.5 text-ink-400">
                                <button
                                  type="button"
                                  aria-expanded={isExpanded}
                                  aria-label={`${isExpanded ? 'Hide' : 'Show'} details for the invoice due ${new Date(inv.due_date).toLocaleDateString('en-KE')}`}
                                  onClick={(e) => { e.stopPropagation(); toggleInvoice(inv.id); }}
                                  className="rounded p-1 -m-1"
                                >
                                  <ChevronRight className={`w-3.5 h-3.5 transition-transform duration-300 ${isExpanded ? 'rotate-90' : ''}`} aria-hidden="true" />
                                </button>
                              </td>
                              <td className="px-5 py-2.5">{new Date(inv.due_date).toLocaleDateString('en-KE')}</td>
                              <td className="px-5 py-2.5 figure text-right">{formatCurrency(Number(inv.total_amount))}</td>
                              <td className="px-5 py-2.5 figure text-right">{formatCurrency(Number(inv.amount_paid))}</td>
                              <td className="px-5 py-2.5">
                                <StatusBadge status={inv.status} hasActivePaymentPlan={inv.has_active_payment_plan} />
                              </td>
                              <td className="px-5 py-2.5" onClick={(e) => e.stopPropagation()}>
                                <div className="flex flex-col gap-1.5 items-start">
                                  <DownloadInvoicePdfLink invoiceId={inv.id} />
                                  {isUnpaid && balance > 0 && (
                                    <PayWithMpesa invoiceId={inv.id} childName={children.length > 1 ? child.full_name : undefined} detail={`Invoice due ${new Date(inv.due_date).toLocaleDateString('en-KE', { day: 'numeric', month: 'short', year: 'numeric' })}`} balance={balance} defaultPhone={phone} onInitiated={handlePaymentInitiated} variant="secondary" />
                                  )}
                                  {inv.payments.length === 0 ? (
                                    isUnpaid ? null : <span className="text-xs text-ink-400">—</span>
                                  ) : (
                                    inv.payments.map((p) => <DownloadReceiptLink key={p.id} paymentId={p.id} />)
                                  )}
                                </div>
                              </td>
                            </tr>
                            {isExpanded && (
                              <tr className="bg-ink-100/40">
                                <td colSpan={6} className="px-5 py-3">
                                  {inv.items.length === 0 ? (
                                    <p className="text-xs text-ink-500">No itemized breakdown available.</p>
                                  ) : (
                                    <table className="w-full text-xs">
                                      <tbody>
                                        {inv.items.map((item, i) => (
                                          <tr key={i} className="h-6">
                                            <td className="text-ink-600 pl-5">{item.name}</td>
                                            <td className="text-ink-400">{item.category}</td>
                                            <td className="text-right figure text-ink-900 pr-5">
                                              {formatCurrency(Number(item.amount))}
                                            </td>
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  )}
                                  {isUnpaid && balance > 0 && (
                                    <div className="mt-3">
                                      <PaymentPlanCard invoiceId={inv.id} />
                                    </div>
                                  )}
                                </td>
                              </tr>
                            )}
                          </Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </ParentShell>
  );
}
