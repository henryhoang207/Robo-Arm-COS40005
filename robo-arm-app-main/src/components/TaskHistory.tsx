import { useState } from 'react';
import { TASK_STATUS } from '../config/levels';
import { useStore } from '../state/store';
import { sortTasks } from '../state/tasks';
import { fmt, useT } from '../strings';
import { runExportUrl } from '../transport';
import { commandLabel } from '../utils/commandText';
import { formatClock, formatDuration } from '../utils/time';
import { Icon } from './Icon';

/** Tasks shown at first, and added by each "Show more". */
export const HISTORY_PAGE = 4;

/** Newest first, running task pinned on top; the latest few, then "Show more". */
export function TaskHistory() {
  const t = useT();
  const tasks = useStore((s) => s.tasks);
  const now = useStore((s) => s.now);
  const [limit, setLimit] = useState(HISTORY_PAGE);
  const sorted = sortTasks(tasks);
  const visible = sorted.slice(0, limit);
  const remaining = sorted.length - visible.length;

  return (
    <section className="rb-card app-history" aria-labelledby="hist-title">
      <div className="rb-card__head app-center">
        <h2 className="rb-card__title app-flex1" id="hist-title">
          {t.history.title}
        </h2>
        <span className="rb-muted app-caption">{t.history.sub}</span>
      </div>
      <div className="rb-card__body">
        {sorted.length === 0 ? (
          <p className="rb-empty app-m0">
            {t.history.empty1}
            <br />
            {t.history.empty2}
          </p>
        ) : (
          <ol className="rb-history" data-testid="task-list">
            {visible.map((task) => {
              const st = TASK_STATUS[task.state];
              const running = task.state === 'running';
              const end = task.endedTs ?? (running ? now : undefined);
              const exportUrl = running ? null : runExportUrl(task.id);
              return (
                <li
                  key={task.id}
                  className={`rb-task ${running ? 'rb-task--running' : ''}`}
                  data-state={task.state}
                >
                  <div className="rb-task__row">
                    <span className="rb-task__id">#{task.id}</span>
                    <span className={`rb-task__status ${st.cls}`}>
                      <Icon name={st.icon} />
                      {t.values.task[task.state]}
                    </span>
                  </div>
                  <div className="rb-task__cmd">{commandLabel(t, task)}</div>
                  <div className="app-task__foot">
                    <div className="rb-task__meta">
                      {running && `${t.history.started} `}
                      <span className="rb-mono">{formatClock(task.startedTs)}</span>
                      {end !== undefined && (
                        <>
                          {' · '}
                          <span className="rb-mono">{formatDuration(end - task.startedTs)}</span>
                        </>
                      )}
                      {task.state === 'stopped' && task.reason && ` · ${task.reason}`}
                    </div>
                    {exportUrl && (
                      <a
                        className="rb-btn rb-btn--quiet app-task__export"
                        href={exportUrl}
                        download
                        aria-label={fmt(t.history.exportLabel, { id: task.id })}
                      >
                        <Icon name="download" />
                        {t.history.export}
                      </a>
                    )}
                  </div>
                  {task.state === 'failed' && task.reason && (
                    <div className="rb-task__reason">{task.reason}</div>
                  )}
                </li>
              );
            })}
          </ol>
        )}
        {(remaining > 0 || limit > HISTORY_PAGE) && (
          <div className="app-history__more">
            {remaining > 0 && (
              <button
                type="button"
                className="rb-btn app-flex1"
                data-testid="history-more"
                onClick={() => setLimit((n) => n + HISTORY_PAGE)}
              >
                <Icon name="more" />
                {fmt(t.history.more, { n: remaining })}
              </button>
            )}
            {limit > HISTORY_PAGE && (
              <button
                type="button"
                className="rb-btn rb-btn--quiet"
                data-testid="history-less"
                onClick={() => setLimit(HISTORY_PAGE)}
              >
                <Icon name="less" />
                {t.history.less}
              </button>
            )}
          </div>
        )}
      </div>
    </section>
  );
}
