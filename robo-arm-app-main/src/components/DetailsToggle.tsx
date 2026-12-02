import { useStore } from '../state/store';
import { useT } from '../strings';
import { Icon } from './Icon';
import { Tooltip } from './Tooltip';

/**
 * Shows or hides the joint table and charts. Hidden, the cameras and the 3D view get the
 * room, for viewers who only watch the robot. The choice is remembered in this browser.
 */
export function DetailsToggle() {
  const t = useT();
  const on = useStore((s) => s.showDetails);
  const setShowDetails = useStore((s) => s.setShowDetails);

  return (
    <Tooltip content={t.details.tip} align="end">
      {(id) => (
        <button
          type="button"
          className="rb-btn app-details-toggle"
          aria-describedby={id}
          data-testid="details-toggle"
          data-state={on ? 'shown' : 'hidden'}
          onClick={() => setShowDetails(!on)}
        >
          <Icon name={on ? 'panelHide' : 'panelShow'} />
          <span className="app-details-toggle__long">{on ? t.details.hide : t.details.show}</span>
          <span className="app-details-toggle__short">
            {on ? t.details.hideShort : t.details.showShort}
          </span>
        </button>
      )}
    </Tooltip>
  );
}
