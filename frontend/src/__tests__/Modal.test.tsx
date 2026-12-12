import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Modal } from '../components/ui/Modal';

describe('Modal', () => {
  it('is drawn outside the page content, so the phone top bar and bottom menu cannot cover it', () => {
    render(
      <main>
        <Modal title="Add student" onClose={() => {}}>
          Form
        </Modal>
      </main>,
    );
    const dialog = screen.getByRole('dialog', { name: 'Add student' });
    expect(dialog.closest('main')).toBeNull();
    expect(document.body.contains(dialog)).toBe(true);
  });
});
