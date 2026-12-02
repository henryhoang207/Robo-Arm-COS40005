import { useEffect, useState } from 'react';
import { config } from '../config';
import { useLiberoMode } from '../config/protocol';
import { useT } from '../strings';
import { CameraTile } from '../components/CameraTile';
import { CommandPanel } from '../components/CommandPanel';
import { JointTable } from '../components/JointTable';
import { PandaCharts } from '../components/PandaCharts';
import { PandaJointTable } from '../components/PandaJointTable';
import { RobotViewer3D } from '../components/RobotViewer3D';
import { TaskHistory } from '../components/TaskHistory';
import { TrajectoryCharts } from '../components/TrajectoryCharts';
import type { DerivedStatus } from '../state/deriveStatus';
import { useStore } from '../state/store';

type TabletTab = 'control' | 'joints' | 'charts';

function useTabletLayout() {
  const [tablet, setTablet] = useState(
    () => typeof window !== 'undefined' && window.matchMedia('(max-width: 1100px)').matches,
  );

  useEffect(() => {
    const media = window.matchMedia('(max-width: 1100px)');
    const update = () => setTablet(media.matches);
    update();
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, []);

  return tablet;
}

export function MonitoringPage({ derived, noUrdf }: { derived: DerivedStatus; noUrdf: boolean }) {
  const large = useStore((s) => s.largeSlot);
  const lang = useStore((s) => s.lang);
  // Joint table + charts are optional: hidden, the cameras and 3D view take the room.
  const showDetails = useStore((s) => s.showDetails);
  // LIBERO demo: same layout as the SO-101 console, switching the 3D viewer, joint table
  // and charts to the 7-DOF Franka Panda arm.
  const libero = useLiberoMode();
  const t = useT();
  const bigCamera = config.cameras.find((c) => c.id === large);
  const arm = libero ? 'panda' : 'so101';
  const tablet = useTabletLayout();
  const liberoNote = (
    <section className="rb-card" data-testid="libero-note">
      <div className="rb-card__body">
        <p className="app-libero-note app-m0">{t.command.liberoScene}</p>
      </div>
    </section>
  );
  const [tabletTab, setTabletTab] = useState<TabletTab>('control');
  // LIBERO: the Franka Panda's own table and charts; SO-101 otherwise.
  const jointTable = libero ? (
    <PandaJointTable derived={derived} />
  ) : (
    <JointTable derived={derived} />
  );
  const charts = libero ? <PandaCharts /> : <TrajectoryCharts />;

  const visual = (
    <section
      className="rb-tablet-visual"
      aria-label={lang === 'vi' ? 'Khu vực quan sát robot' : 'Robot visual monitoring'}
    >
      <div className="rb-tablet-visual__main">
        {bigCamera ? (
          <CameraTile camera={bigCamera} stale={derived.stale} large />
        ) : (
          <RobotViewer3D key={arm} arm={arm} forcePlaceholder={noUrdf} />
        )}
      </div>
      <div className="rb-cams rb-tablet-cams">
        {bigCamera && <RobotViewer3D key={arm} arm={arm} compact forcePlaceholder={noUrdf} />}
        {config.cameras
          .filter((c) => c.id !== bigCamera?.id)
          .map((c) => (
            <CameraTile key={c.id} camera={c} stale={derived.stale} />
          ))}
      </div>
    </section>
  );

  if (!tablet) {
    return (
      <div
        className={`rb-main app-main ${showDetails ? '' : 'app-main--focus'}`}
        data-testid="monitoring-main"
        data-details={showDetails ? 'shown' : 'hidden'}
      >
        <div className="rb-col rb-col--left">
          <CommandPanel derived={derived} />
          {libero && !showDetails && liberoNote}
          <TaskHistory />
        </div>
        <div className="rb-col rb-col--center">
          {bigCamera ? (
            <CameraTile camera={bigCamera} stale={derived.stale} large />
          ) : (
            <RobotViewer3D key={arm} arm={arm} forcePlaceholder={noUrdf} />
          )}
          <div className="rb-cams">
            {bigCamera && <RobotViewer3D key={arm} arm={arm} compact forcePlaceholder={noUrdf} />}
            {config.cameras
              .filter((c) => c.id !== bigCamera?.id)
              .map((c) => (
                <CameraTile key={c.id} camera={c} stale={derived.stale} />
              ))}
          </div>
        </div>
        {showDetails && (
          <div className="rb-col rb-col--right" data-testid="details-column">
            {libero && liberoNote}
            {jointTable}
            {charts}
          </div>
        )}
      </div>
    );
  }

  // Without the details there is only the control panel, so no tab bar.
  const activeTab: TabletTab = showDetails ? tabletTab : 'control';
  const tabs: { id: TabletTab; label: string }[] = !showDetails
    ? []
    : lang === 'vi'
      ? [
          { id: 'control', label: 'Điều khiển' },
          { id: 'joints', label: 'Trạng thái khớp' },
          { id: 'charts', label: 'Biểu đồ' },
        ]
      : [
          { id: 'control', label: 'Control' },
          { id: 'joints', label: 'Joint status' },
          { id: 'charts', label: 'Charts' },
        ];

  return (
    <div className="rb-tablet-layout">
      {visual}
      <section
        className="rb-tablet-panel"
        aria-label={lang === 'vi' ? 'Bảng điều khiển' : 'Control panel'}
      >
        {tabs.length > 0 && (
          <div
            className="rb-tablet-tabs"
            role="tablist"
            aria-label={lang === 'vi' ? 'Các khu vực điều khiển' : 'Control sections'}
          >
            {tabs.map((tab) => (
              <button
                className="rb-tablet-tabs__button"
                key={tab.id}
                id={`tablet-tab-${tab.id}`}
                type="button"
                role="tab"
                aria-selected={activeTab === tab.id}
                aria-controls={`tablet-panel-${tab.id}`}
                onClick={() => setTabletTab(tab.id)}
              >
                {tab.label}
              </button>
            ))}
          </div>
        )}
        <div
          className="rb-tablet-panel__content"
          id={tabs.length > 0 ? `tablet-panel-${activeTab}` : undefined}
          role={tabs.length > 0 ? 'tabpanel' : undefined}
          aria-labelledby={tabs.length > 0 ? `tablet-tab-${activeTab}` : undefined}
        >
          {activeTab === 'control' && (
            <div className="rb-tablet-control">
              <CommandPanel derived={derived} />
              <TaskHistory />
              {libero && liberoNote}
            </div>
          )}
          {activeTab === 'joints' && jointTable}
          {activeTab === 'charts' && charts}
        </div>
      </section>
    </div>
  );
}
