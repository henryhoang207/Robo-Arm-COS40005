import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HISTORY_PAGE, TaskHistory } from '../components/TaskHistory';
import { initialUi, useStore } from '../state/store';
import { MockTransport } from '../transport/MockTransport';
import type { TaskInfo } from '../types/messages';
import { App } from './App';

function renderApp() {
  return render(
    <App createTransport={() => new MockTransport('empty-history')} scenario="empty-history" />,
  );
}

async function advance(ms: number) {
  await act(async () => {
    vi.advanceTimersByTime(ms);
  });
}

/** Pretend the screen is a tablet (the layout switches at 1100 px). */
function tabletScreen() {
  return vi.spyOn(window, 'matchMedia').mockImplementation(
    (query: string) =>
      ({
        matches: query.includes('1100px'),
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => false,
      }) as MediaQueryList,
  );
}

function task(id: number, state: TaskInfo['state']): TaskInfo {
  return {
    id,
    command: 'pick the red cube and put it in the box',
    templateId: 'pick_into_box',
    params: { object: 'red_ball' },
    state,
    startedTs: 1_000 * id,
    ...(state === 'running' ? {} : { endedTs: 1_000 * id + 500 }),
  };
}

describe('Monitoring layout', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    localStorage.clear();
    useStore.getState().reset();
    useStore.setState({ ...initialUi(), lang: 'vi' });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('has no pipeline strip (left for Project B)', async () => {
    renderApp();
    await advance(1500);
    expect(screen.queryByRole('group', { name: 'Chuỗi xử lý' })).toBeNull();
    expect(document.querySelector('.rb-pipeline')).toBeNull();
  });

  it('hides and shows the joint table and charts, and remembers the choice', async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderApp();
    await advance(1500);

    expect(screen.getByTestId('monitoring-main')).toHaveAttribute('data-details', 'shown');
    expect(screen.getByTestId('details-column')).toBeInTheDocument();
    expect(screen.getByText('Trạng thái khớp')).toBeInTheDocument();
    expect(screen.getByTestId('details-toggle')).toHaveTextContent('Ẩn bảng khớp và biểu đồ');

    await user.click(screen.getByTestId('details-toggle'));
    expect(screen.getByTestId('monitoring-main')).toHaveAttribute('data-details', 'hidden');
    expect(screen.queryByTestId('details-column')).toBeNull();
    expect(screen.queryByText('Trạng thái khớp')).toBeNull();
    expect(screen.queryByText('Quỹ đạo khớp theo thời gian')).toBeNull();
    // What stays: command, history, the 3D card and both cameras.
    expect(screen.getByRole('heading', { name: 'Ra lệnh' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Lịch sử task' })).toBeInTheDocument();
    expect(screen.getByText('Mô hình 3D · thời gian thực')).toBeInTheDocument();
    expect(document.querySelectorAll('.rb-cams .rb-camera')).toHaveLength(2);
    expect(screen.getByTestId('details-toggle')).toHaveTextContent('Hiện bảng khớp và biểu đồ');
    // Remembered for the next visit.
    expect(localStorage.getItem('robo-arm.details')).toBe('hidden');
    expect(initialUi().showDetails).toBe(false);

    await user.click(screen.getByTestId('details-toggle'));
    expect(screen.getByTestId('details-column')).toBeInTheDocument();
    expect(screen.getByText('Trạng thái khớp')).toBeInTheDocument();
    expect(localStorage.getItem('robo-arm.details')).toBe('shown');
    expect(initialUi().showDetails).toBe(true);
  });

  it('the toggle is only on the monitoring tab', async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderApp();
    await advance(1500);
    expect(screen.getByTestId('details-toggle')).toBeInTheDocument();
    await user.click(screen.getByRole('tab', { name: 'Tutorial' }));
    expect(screen.queryByTestId('details-toggle')).toBeNull();
  });

  it('on a tablet, hiding the details drops the joint and chart tabs', async () => {
    tabletScreen();
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    renderApp();
    await advance(1500);

    await user.click(screen.getByRole('tab', { name: 'Biểu đồ' }));
    expect(screen.getByText('Quỹ đạo khớp theo thời gian')).toBeInTheDocument();

    await user.click(screen.getByTestId('details-toggle'));
    expect(screen.queryByRole('tablist', { name: 'Các khu vực điều khiển' })).toBeNull();
    expect(screen.queryByText('Quỹ đạo khớp theo thời gian')).toBeNull();
    // Only the control panel is left, shown straight away.
    expect(screen.getByRole('heading', { name: 'Ra lệnh' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Lịch sử task' })).toBeInTheDocument();

    await user.click(screen.getByTestId('details-toggle'));
    expect(screen.getByRole('tab', { name: 'Trạng thái khớp' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Điều khiển' })).toHaveAttribute(
      'aria-selected',
      'false',
    );
  });
});

describe('Task history', () => {
  beforeEach(() => {
    localStorage.clear();
    useStore.getState().reset();
    useStore.setState({ ...initialUi(), lang: 'vi' });
  });

  it(`shows the latest ${HISTORY_PAGE}, the running task first, then more on demand`, async () => {
    const user = userEvent.setup();
    useStore.setState({
      tasks: [1, 2, 3, 4, 5, 6, 7, 8].map((id) => task(id, 'done')).concat(task(9, 'running')),
    });
    render(<TaskHistory />);
    const ids = () =>
      within(screen.getByTestId('task-list'))
        .getAllByRole('listitem')
        .map((li) => li.querySelector('.rb-task__id')?.textContent);

    expect(ids()).toEqual(['#9', '#8', '#7', '#6']);
    expect(screen.getByTestId('history-more')).toHaveTextContent('Xem thêm (5 task trước)');
    expect(screen.queryByTestId('history-less')).toBeNull();

    await user.click(screen.getByTestId('history-more'));
    expect(ids()).toEqual(['#9', '#8', '#7', '#6', '#5', '#4', '#3', '#2']);
    expect(screen.getByTestId('history-more')).toHaveTextContent('Xem thêm (1 task trước)');

    await user.click(screen.getByTestId('history-more'));
    expect(ids()).toHaveLength(9);
    expect(screen.queryByTestId('history-more')).toBeNull();

    await user.click(screen.getByTestId('history-less'));
    expect(ids()).toEqual(['#9', '#8', '#7', '#6']);
    expect(screen.queryByTestId('history-less')).toBeNull();
  });

  it('has no buttons while everything fits', () => {
    useStore.setState({ tasks: [1, 2, 3].map((id) => task(id, 'done')) });
    render(<TaskHistory />);
    expect(within(screen.getByTestId('task-list')).getAllByRole('listitem')).toHaveLength(3);
    expect(screen.queryByTestId('history-more')).toBeNull();
    expect(screen.queryByTestId('history-less')).toBeNull();
  });
});
