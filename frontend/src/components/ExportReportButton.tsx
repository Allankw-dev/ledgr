import { useState } from 'react';
import { FileSpreadsheet, FileText } from 'lucide-react';
import { exportBursarReport } from '../api/school';
import { saveFile, XLSX_MIME } from '../lib/download';

interface ExportReportButtonProps {
  termId: string;
  termName: string;
}

/** The term's fee report. Excel is the one to open and print; CSV is plain data for other software and has no
 * column widths or number formats, so it is offered second and says so. */
export function ExportReportButton({ termId, termName }: ExportReportButtonProps) {
  const [downloading, setDownloading] = useState<'xlsx' | 'csv' | null>(null);

  async function handleDownload(format: 'xlsx' | 'csv') {
    setDownloading(format);
    try {
      const blob = await exportBursarReport(termId, format);
      const name = `bursar-report-${termName.trim().replace(/\s+/g, '-')}.${format}`;
      saveFile(blob, name, format === 'xlsx' ? XLSX_MIME : 'text/csv');
    } catch {
      alert('Could not generate the report. Try again in a moment.');
    } finally {
      setDownloading(null);
    }
  }

  return (
    <div className="flex items-center gap-3">
      <button
        onClick={() => handleDownload('csv')}
        disabled={downloading !== null}
        title="Plain data for importing into other software. Use Excel to read or print the report."
        className="text-xs text-ink-600 hover:text-ink-900 hover:underline underline-offset-2 flex items-center gap-1 disabled:opacity-60 disabled:no-underline"
      >
        <FileText className="w-3.5 h-3.5" /> {downloading === 'csv' ? 'Preparing…' : 'CSV (for other software)'}
      </button>
      <button
        onClick={() => handleDownload('xlsx')}
        disabled={downloading !== null}
        className="rounded-full bg-lime text-[#0B1203] font-semibold text-xs px-3.5 py-1.5 flex items-center gap-1.5 disabled:opacity-50"
      >
        <FileSpreadsheet className="w-3.5 h-3.5" /> {downloading === 'xlsx' ? 'Preparing…' : 'Export Excel'}
      </button>
    </div>
  );
}
