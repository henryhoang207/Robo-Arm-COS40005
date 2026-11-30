// Live arm switcher (`GET /api/v1/arms`, `POST /api/v1/arm`) for unified multi-arm mode.
import { useCallback, useEffect, useState } from 'react';
import { useStore } from '../state/store';
import { apiBase } from '../transport';
import type { ArmId } from '../types/messages';

export interface ArmOption {
  id: ArmId;
  label: string;
  sim_link?: string;
  board_link?: string;
}

export interface ArmsInfo {
  active: ArmId;
  switchable: boolean;
  arms: ArmOption[];
}

export function useArms() {
  const armSwitchKey = useStore((s) => s.armSwitchKey);
  const setActiveArm = useStore((s) => s.setActiveArm);
  const applyArmSwitch = useStore((s) => s.applyArmSwitch);
  const [info, setInfo] = useState<ArmsInfo | null>(null);
  const [switching, setSwitching] = useState(false);

  useEffect(() => {
    const base = apiBase();
    if (base === null) return;
    const ctrl = new AbortController();
    fetch(`${base}/api/v1/arms`, { signal: ctrl.signal })
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((data: ArmsInfo) => {
        if (data && (data.active === 'so101' || data.active === 'panda')) {
          setInfo(data);
          setActiveArm(data.active);
        }
      })
      .catch(() => {
        /* older single-arm BE or mock: switcher stays hidden */
      });
    return () => ctrl.abort();
  }, [armSwitchKey, setActiveArm]);

  const switchArm = useCallback(
    async (arm: ArmId): Promise<boolean> => {
      const base = apiBase();
      if (base === null || switching || info?.active === arm) return false;
      setSwitching(true);
      try {
        const r = await fetch(`${base}/api/v1/arm`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ arm }),
        });
        if (!r.ok) return false;
        const data = (await r.json()) as ArmsInfo;
        setInfo({
          active: data.active,
          switchable: data.switchable,
          arms: data.arms,
        });
        applyArmSwitch(data.active);
        return true;
      } catch {
        return false;
      } finally {
        setSwitching(false);
      }
    },
    [applyArmSwitch, info?.active, switching],
  );

  return {
    active: info?.active ?? null,
    switchable: !!info?.switchable,
    arms: info?.arms ?? [],
    switching,
    switchArm,
  };
}
