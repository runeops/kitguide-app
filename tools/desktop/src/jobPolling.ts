import type { Job } from './api';

export async function observeJobPoll(
  readStatus: (action: 'job_status') => Promise<Job | null>,
  observe: (job: Job | null) => Promise<void>,
  engineStopped: () => void,
) {
  try {
    await observe(await readStatus('job_status'));
  } catch (reason) {
    // The host keeps a dead engine disconnected until Kitguide restarts.
    if (reason && typeof reason === 'object' && 'code' in reason && reason.code === 'engine_stopped') {
      engineStopped();
    }
    // Keep polling after other status errors.
  }
}
