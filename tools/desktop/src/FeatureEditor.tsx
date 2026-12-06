import { createElement, useEffect, useRef } from 'react';
import { readWaypointFile, request, saveFeaturePlan } from './api';
import type { Action } from './api';
import '../../gui/feature-editor.js';
import '../../gui/feature-editor.css';

type Editor = HTMLElement & { transport: (action: string, payload: object) => Promise<unknown> };
const actions: Record<string, Action> = {
  snapshot: 'feature_snapshot', save: 'feature_save', remove: 'feature_save', reset: 'feature_save',
  draft: 'feature_draft', accept: 'feature_accept', undo: 'feature_undo', import: 'feature_import',
};

export default function FeatureEditor({ onBusy, onInstall, reloadToken = 0 }: { onBusy: (busy: boolean) => void; onInstall: (url: string) => void; reloadToken?: number }) {
  const element = useRef<Editor | null>(null);
  useEffect(() => {
    const node = element.current;
    if (!node) return;
    node.transport = async (action, payload) => {
      onBusy(true);
      try {
        if (action === 'export') {
          const saved = await saveFeaturePlan();
          const files = saved.files > 1 ? ` Exported ${saved.files} files (up to 30 features and 256 KB each).` : '';
          return { message: saved.saved ? `Feature plan exported. Private notes stayed on this PC.${files}` : 'Export cancelled.' };
        }
        if (action === 'import') {
          const document = await readWaypointFile();
          if (!document) return request('feature_snapshot', {});
          return request(actions.import, { ...payload, document });
        }
        if (!actions[action]) throw new Error('Unknown feature action.');
        return await request(actions[action], payload);
      } finally { onBusy(false); }
    };
    const install = (event: Event) => {
      const url = (event as CustomEvent<{ url?: string }>).detail?.url;
      if (url) onInstall(url);
    };
    node.addEventListener('install-addon', install);
    return () => node.removeEventListener('install-addon', install);
  }, [onBusy, onInstall, reloadToken]);
  return createElement('feature-owner-editor', { ref: element });
}
