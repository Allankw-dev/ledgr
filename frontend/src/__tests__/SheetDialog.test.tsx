import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { SheetDialog } from '../components/ui/SheetDialog';

function open(onClose = vi.fn()) {
  render(
    <>
      <button type="button">Opener</button>
      <SheetDialog title="Message a teacher" onClose={onClose} panelClassName="panel">
        <input aria-label="Search teachers" />
        <button type="button">Ms Wanjiku</button>
      </SheetDialog>
    </>,
  );
  return onClose;
}

describe('SheetDialog', () => {
  it('is announced as a dialog named by its title', () => {
    open();
    const dialog = screen.getByRole('dialog', { name: 'Message a teacher' });
    expect(dialog.getAttribute('aria-modal')).toBe('true');
  });

  it('moves focus into the dialog, to its first field', () => {
    open();
    expect(document.activeElement).toBe(screen.getByLabelText('Search teachers'));
  });

  it('closes on Escape, on the close button and on a tap outside, but not on a tap inside', () => {
    const onClose = open();
    fireEvent.click(screen.getByRole('button', { name: 'Ms Wanjiku' }));
    expect(onClose).not.toHaveBeenCalled();

    fireEvent.keyDown(window, { key: 'Escape' });
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    fireEvent.click(screen.getByRole('dialog').parentElement!);
    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it('keeps Tab inside the dialog', () => {
    open();
    const last = screen.getByRole('button', { name: 'Ms Wanjiku' });
    last.focus();
    fireEvent.keyDown(last, { key: 'Tab' });
    expect(document.activeElement).not.toBe(screen.getByRole('button', { name: 'Opener' }));
    expect(screen.getByRole('dialog').contains(document.activeElement)).toBe(true);
  });
});
