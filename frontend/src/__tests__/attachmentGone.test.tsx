import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { AxiosError, type AxiosResponse } from 'axios';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { isNotFound } from '../api/client';
import { AttachmentView } from '../components/ClassGroupChat';
import { DirectAttachment } from '../components/DirectChat';

const fetchDirectAttachment = vi.fn();
const getAttachmentUrl = vi.fn();
vi.mock('../api/direct', async () => ({
  ...(await vi.importActual<typeof import('../api/direct')>('../api/direct')),
  fetchDirectAttachment: (...args: unknown[]) => fetchDirectAttachment(...args),
}));
vi.mock('../api/classGroups', async () => ({
  ...(await vi.importActual<typeof import('../api/classGroups')>('../api/classGroups')),
  getAttachmentUrl: (...args: unknown[]) => getAttachmentUrl(...args),
}));

function httpError(status: number) {
  return new AxiosError('request failed', 'ERR_BAD_RESPONSE', undefined, undefined, { status, data: {} } as AxiosResponse);
}

const image = { name: 'receipt.png', mime: 'image/png', size: 2048, is_image: true };
const pdf = { name: 'term-report.pdf', mime: 'application/pdf', size: 4096, is_image: false };
let n = 0;
const nextId = () => `m${++n}`; // each component keeps a per-message cache, so never reuse an id

describe('isNotFound', () => {
  it('is true only for a 404 from the server', () => {
    expect(isNotFound(httpError(404))).toBe(true);
    expect(isNotFound(httpError(503))).toBe(false);
    expect(isNotFound(new Error('network'))).toBe(false);
  });
});

describe('a private-chat file that is gone', () => {
  beforeEach(() => {
    fetchDirectAttachment.mockReset();
  });

  it('says so once, instead of offering a retry that can never work', async () => {
    fetchDirectAttachment.mockImplementation(() => Promise.reject(httpError(404)));
    render(<DirectAttachment conversationId="c1" messageId={nextId()} attachment={image} />);
    expect(await screen.findByText('This file is no longer available')).toBeTruthy();
    expect(screen.queryByText(/tap to retry/i)).toBeNull();
    expect(fetchDirectAttachment).toHaveBeenCalledTimes(1);
  });

  it('marks a document as gone and stops trying', async () => {
    fetchDirectAttachment.mockImplementation(() => Promise.reject(httpError(404)));
    render(<DirectAttachment conversationId="c1" messageId={nextId()} attachment={pdf} />);
    const button = screen.getByRole('button');
    fireEvent.click(button);
    expect(await screen.findByText('No longer available')).toBeTruthy();
    expect((button as HTMLButtonElement).disabled).toBe(true);
  });

  it('still offers a retry for a passing failure', async () => {
    fetchDirectAttachment.mockImplementation(() => Promise.reject(httpError(503)));
    render(<DirectAttachment conversationId="c1" messageId={nextId()} attachment={image} />);
    expect(await screen.findByText(/tap to retry/i)).toBeTruthy();
  });
});

describe('a class-group file that is gone', () => {
  beforeEach(() => {
    getAttachmentUrl.mockReset();
  });

  it('shows it as gone and asks for a link only once', async () => {
    getAttachmentUrl.mockImplementation(() => Promise.reject(httpError(404)));
    render(<AttachmentView classId="k1" messageId={nextId()} attachment={image} />);
    expect(await screen.findByText('This file is no longer available')).toBeTruthy();
    await waitFor(() => expect(getAttachmentUrl).toHaveBeenCalledTimes(1));
  });

  it('shows a retry instead of a placeholder that pulses forever', async () => {
    getAttachmentUrl.mockImplementationOnce(() => Promise.reject(httpError(503))).mockResolvedValueOnce({ ...image, url: 'https://files.example/receipt.png', expires_in: 300 });
    render(<AttachmentView classId="k1" messageId={nextId()} attachment={image} />);
    fireEvent.click(await screen.findByText(/tap to retry/i));
    expect(await screen.findByRole('img', { name: 'receipt.png' })).toBeTruthy();
  });

  it('labels a gone document and does not keep asking', async () => {
    getAttachmentUrl.mockImplementation(() => Promise.reject(httpError(404)));
    render(<AttachmentView classId="k1" messageId={nextId()} attachment={pdf} />);
    expect(await screen.findByText('No longer available')).toBeTruthy();
    fireEvent.click(screen.getByText('term-report.pdf'));
    expect(getAttachmentUrl).toHaveBeenCalledTimes(1);
  });
});
