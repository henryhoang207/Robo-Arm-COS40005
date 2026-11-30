import type { KeyboardEvent } from 'react';
import { config } from '../config';
import { useArms } from '../config/arms';
import { useLiberoMode } from '../config/protocol';
import { Icon } from '../components/Icon';
import { StopButton } from '../components/StopButton';
import type { DerivedStatus } from '../state/deriveStatus';
import { useStore } from '../state/store';
import type { Lang, Tab } from '../state/types';
import { useT } from '../strings';

const TABS: Tab[] = ['monitoring', 'tutorial'];
const LANGS: Lang[] = ['vi', 'en'];

export function Header({ derived }: { derived: DerivedStatus }) {
  const t = useT();
  const tab = useStore((s) => s.tab);
  const setTab = useStore((s) => s.setTab);
  const lang = useStore((s) => s.lang);
  const setLang = useStore((s) => s.setLang);
  const sendReady = useStore((s) => s.sendReady);
  const libero = useLiberoMode();
  const { active: activeArm, switchable, arms, switching, switchArm } = useArms();
  const armBusy = switching || derived.task.state === 'running';

  const onTabKey = (e: KeyboardEvent<HTMLButtonElement>) => {
    if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
    const i = TABS.indexOf(tab);
    const next = TABS[(i + (e.key === 'ArrowRight' ? 1 : TABS.length - 1)) % TABS.length]!;
    setTab(next);
    document.getElementById(`tab-${next}`)?.focus();
  };

  return (
    <header className="rb-header">
      <StopButton />
      {derived.needsReady && (
        <button
          type="button"
          className="rb-hbtn"
          aria-disabled={!derived.canReady}
          onClick={() => derived.canReady && sendReady()}
        >
          <Icon name="play" />
          {t.stop.ready}
        </button>
      )}
      <nav className="rb-header__tabs" role="tablist" aria-label={t.tabs.label}>
        {TABS.map((id) => (
          <button
            key={id}
            id={`tab-${id}`}
            type="button"
            role="tab"
            className="rb-htab"
            aria-selected={tab === id}
            aria-controls="main"
            tabIndex={tab === id ? 0 : -1}
            onClick={() => setTab(id)}
            onKeyDown={onTabKey}
          >
            {t.tabs[id]}
          </button>
        ))}
      </nav>
      <div className="rb-header__project">
        <div className="rb-header__name">{config.projectName}</div>
        <div className="rb-header__sub">{libero ? t.projectSubPanda : t.projectSub}</div>
      </div>
      {switchable && arms.length > 1 && (
        <div
          className="rb-lang rb-arm-switch"
          role="group"
          aria-label={t.arms.label}
          title={armBusy ? t.arms.busyTip : undefined}
          data-testid="arm-switcher"
        >
          {arms.map((opt) => (
            <button
              key={opt.id}
              type="button"
              aria-pressed={activeArm === opt.id}
              disabled={armBusy && activeArm !== opt.id}
              data-arm={opt.id}
              onClick={() => {
                if (!armBusy && activeArm !== opt.id) void switchArm(opt.id);
              }}
            >
              {opt.label}
            </button>
          ))}
        </div>
      )}
      <div className="rb-lang" role="group" aria-label={t.lang.label}>
        {LANGS.map((l) => (
          <button
            key={l}
            type="button"
            lang={l}
            aria-pressed={lang === l}
            onClick={() => setLang(l)}
          >
            {t.lang[l]}
          </button>
        ))}
      </div>
    </header>
  );
}
