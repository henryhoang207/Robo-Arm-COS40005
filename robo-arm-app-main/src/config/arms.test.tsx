import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Header } from '../app/Header';
import { resetProtocolCache } from './protocol';
import { deriveStatus } from '../state/deriveStatus';
import { initialMonitorState, useStore } from '../state/store';

vi.mock('../transport', () => ({
  apiBase: () => 'http://localhost:8001',
  cameraStreamUrl: (id: string) => `http://localhost:8001/api/camera/${id}/stream`,
}));

describe('live arm switcher', () => {
  beforeEach(() => {
    useStore.getState().reset();
    resetProtocolCache();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders SO-101 | Franka Panda toggle in multi-arm mode and switches cleanly', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/arms')) {
        return new Response(
          JSON.stringify({
            active: 'so101',
            switchable: true,
            arms: [
              { id: 'so101', label: 'SO-101' },
              { id: 'panda', label: 'Franka Panda' },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/v1/protocol')) {
        const isPanda = useStore.getState().activeArm === 'panda';
        return new Response(
          JSON.stringify({
            id: isPanda ? 'libero_goal_8' : 'dev_v1',
            template_id: isPanda ? 'libero_free' : 'pick_into_box',
            object: isPanda ? 'libero_goal/8' : 'red_ball',
            ui_text: isPanda ? 'put the bowl on the plate' : 'pick the red ball',
            free_text: isPanda,
            max_text_chars: 200,
            suggestions: [],
          }),
          { status: 200 },
        );
      }
      if (url.endsWith('/api/v1/arm') && init?.method === 'POST') {
        return new Response(
          JSON.stringify({
            active: 'panda',
            switchable: true,
            arms: [
              { id: 'so101', label: 'SO-101' },
              { id: 'panda', label: 'Franka Panda' },
            ],
          }),
          { status: 200 },
        );
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    // Seed stale sample & pipeline state so we verify switch clears them.
    useStore.setState({
      pipeline: { type: 'pipeline', ts: 1, steps: { ai: 8000 } },
      arm: [{ t: 1, ts: 1, q: [0, 0, 0, 0, 0, 0, 0], v: [0, 0, 0, 0, 0, 0, 0], gripper: null, eefMm: null, step: 1, plannedEefMm: null }],
    });

    const derived = deriveStatus(useStore.getState());
    render(<Header derived={derived} />);

    const switcher = await screen.findByTestId('arm-switcher');
    expect(switcher).toBeTruthy();
    const pandaBtn = screen.getByRole('button', { name: 'Franka Panda' });
    fireEvent.click(pandaBtn);

    await waitFor(() => {
      expect(useStore.getState().activeArm).toBe('panda');
    });
    expect(useStore.getState().armSwitchKey).toBe(1);
    expect(useStore.getState().pipeline).toBeNull();
    expect(useStore.getState().arm).toEqual([]);
  });

  it('disables switching while a task is running', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/v1/arms')) {
          return new Response(
            JSON.stringify({
              active: 'so101',
              switchable: true,
              arms: [
                { id: 'so101', label: 'SO-101' },
                { id: 'panda', label: 'Franka Panda' },
              ],
            }),
            { status: 200 },
          );
        }
        return new Response(
          JSON.stringify({
            id: 'dev_v1',
            template_id: 'pick_into_box',
            object: 'red_ball',
            ui_text: 'pick',
            free_text: false,
            max_text_chars: 200,
            suggestions: [],
          }),
          { status: 200 },
        );
      }),
    );

    const runningState = {
      ...initialMonitorState(),
      web: 'connected' as const,
      synced: true,
      usb: 'plugged' as const,
      robot: 'moving' as const,
      task: { id: 1, state: 'running' as const },
    };
    render(<Header derived={deriveStatus(runningState)} />);

    const pandaBtn = await screen.findByRole('button', { name: 'Franka Panda' });
    expect((pandaBtn as HTMLButtonElement).disabled).toBe(true);
  });

  it('handles arm_changed websocket messages idempotently', () => {
    useStore.getState().setActiveArm('so101');
    useStore.getState().receive({ type: 'arm_changed', ts: 100, arm: 'panda' }, 100);
    expect(useStore.getState().activeArm).toBe('panda');
    expect(useStore.getState().armSwitchKey).toBe(1);

    // Repeating the same arm is a no-op (does not double-bump armSwitchKey)
    useStore.getState().receive({ type: 'arm_changed', ts: 101, arm: 'panda' }, 101);
    expect(useStore.getState().armSwitchKey).toBe(1);
  });
});
