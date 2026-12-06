import { beforeEach, describe, expect, it, vi } from 'vitest';
import { observeJobPoll } from './jobPolling';

const request = vi.fn();

beforeEach(() => {
  request.mockReset();
});

describe('Native job polling', () => {
  it.each([
    ['child already exited', 'The engine stopped. Restart Kitguide; interrupted changes remain recoverable.'],
    ['unexpected EOF', 'The engine stopped unexpectedly. Reopen Kitguide to inspect recovery.'],
    ['different wording', 'An updated recovery message.'],
  ])('reports an engine exit without replaying the active update (%s)', async (_path, message) => {
    const runningJob = { id: 'update-one', state: 'running', action: 'update' };
    const reason = Object.assign(new Error(message), { code: 'engine_stopped' });
    request.mockResolvedValueOnce(runningJob).mockRejectedValueOnce(reason);
    const observe = vi.fn();
    const engineStopped = vi.fn();
    await observeJobPoll(request, observe, engineStopped);
    await observeJobPoll(request, observe, engineStopped);
    expect(observe.mock.calls).toEqual([[runningJob]]);
    expect(engineStopped).toHaveBeenCalledTimes(1);
    expect(request.mock.calls).toEqual([['job_status'], ['job_status']]);
  });

  it('allows a later status poll after a transient error', async () => {
    const complete = { id: 'update-one', state: 'complete', action: 'update' };
    request.mockRejectedValueOnce(Object.assign(
      new Error('The engine stopped. Restart Kitguide; interrupted changes remain recoverable.'),
      { code: 'transient_error' },
    ))
      .mockResolvedValueOnce(complete);
    const observe = vi.fn();
    const engineStopped = vi.fn();
    await observeJobPoll(request, observe, engineStopped);
    await observeJobPoll(request, observe, engineStopped);
    expect(engineStopped).not.toHaveBeenCalled();
    expect(observe.mock.calls).toEqual([[complete]]);
    expect(request.mock.calls).toEqual([['job_status'], ['job_status']]);
  });
});
