import { useEffect, useState, type FormEvent } from 'react';
import { config, type ObjectId, type TemplateId } from '../config';
import { useProfiles } from '../config/profiles';
import { previewGoal, useProtocol, type GoalPreview } from '../config/protocol';
import type { DerivedStatus } from '../state/deriveStatus';
import { useStore } from '../state/store';
import type { CommandRecord } from '../state/types';
import { fmt, useT, type Strings } from '../strings';
import { formatNumber } from '../utils/units';
import { Icon, type IconName } from './Icon';

/** Template -> object -> exact preview -> Send, then the lifecycle of the last command. */
export function CommandPanel({ derived }: { derived: DerivedStatus }) {
  const t = useT();
  const sendCommand = useStore((s) => s.sendCommand);
  const commands = useStore((s) => s.commands);
  const [templateId, setTemplateId] = useState<TemplateId>(config.templates[0]!.id);
  const [object, setObject] = useState<ObjectId>(config.objects[0]!.id);
  const [pickedProfile, setProfileId] = useState('');
  const profiles = useProfiles();
  const armSwitchKey = useStore((s) => s.armSwitchKey);
  const driver = useStore((s) => s.driver);
  const enabledProfiles = profiles.filter((p) => p.enabled);
  // Derived, not synced in an effect: a pick that is no longer offered (the arm switched)
  // falls back to the only usable profile, or none; right after an arm switch with nothing
  // picked, the only usable profile is chosen.
  const profileId = profiles.some((p) => p.id === pickedProfile)
    ? pickedProfile
    : (pickedProfile || armSwitchKey > 0) && enabledProfiles.length === 1
      ? enabledProfiles[0]!.id
      : '';
  const chosen = profiles.find((p) => p.id === profileId);
  const blockedProfiles = profiles.filter((p) => !p.enabled);

  const template = config.templates.find((x) => x.id === templateId) ?? config.templates[0]!;
  // LIBERO demo (free-text protocol): a prompt box replaces template + object.
  const protocol = useProtocol();
  const free = protocol?.free_text === true;
  const availableObjects =
    protocol?.objects && protocol.objects.length > 0
      ? config.objects.filter((o) => protocol.objects!.includes(o.id))
      : config.objects;
  const activeObject: ObjectId = availableObjects.some((o) => o.id === object)
    ? object
    : (availableObjects[0]?.id ?? config.objects[0]!.id);
  const params = { object: activeObject };
  // The typed prompt and its preview belong to one protocol on one arm: after a protocol
  // change or an arm switch both are dropped, so the box starts again from the protocol's text.
  const promptKey = `${armSwitchKey}:${protocol?.id ?? ''}`;
  const [typed, setTyped] = useState<{ key: string; text: string } | null>(null);
  const prompt = typed && typed.key === promptKey ? typed.text : null;
  const setPrompt = (text: string) => setTyped({ key: promptKey, text });
  const promptText = prompt ?? protocol?.ui_text ?? '';
  // The preview is kept with the text it answers, so a stale answer is never shown.
  const [checked, setChecked] = useState<{
    key: string;
    text: string;
    goal: GoalPreview | null;
  } | null>(null);
  const goal =
    checked && checked.key === promptKey && checked.text === promptText ? checked.goal : null;
  useEffect(() => {
    if (!free || !promptText.trim()) return;
    const ctrl = new AbortController();
    const timer = window.setTimeout(() => {
      void previewGoal(promptText, ctrl.signal).then(
        (g) => !ctrl.signal.aborted && setChecked({ key: promptKey, text: promptText, goal: g }),
      );
    }, 300);
    return () => {
      ctrl.abort();
      window.clearTimeout(timer);
    };
  }, [free, promptText, promptKey]);
  const preview = free ? promptText : template.build(params);
  const reason = derived.sendBlockReason
    ? fmt(t.command.blocked[derived.sendBlockReason], { task: derived.task.id ?? '' })
    : !profileId
      ? t.command.needProfile
      : null;
  const promptOk =
    !free ||
    (promptText.trim().length > 0 && promptText.length <= (protocol?.max_text_chars ?? 300));
  const canSend = derived.canSend && !!chosen?.enabled && promptOk;
  const last = commands.findLast((c) => c.kind === 'command');

  const onSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (!canSend) return;
    if (free && protocol)
      sendCommand(protocol.template_id, { object: protocol.object }, profileId, promptText);
    else sendCommand(template.id, params, profileId);
  };

  return (
    <section className="rb-card" aria-labelledby="cmd-title">
      <div className="rb-card__head">
        <h2 className="rb-card__title" id="cmd-title">
          {t.command.title}
        </h2>
      </div>
      <form className="rb-card__body app-stack-4" onSubmit={onSubmit}>
        {free && protocol ? (
          <div className="rb-field">
            <label className="rb-field__label" htmlFor="cmd-prompt">
              {t.command.prompt}
            </label>
            <input
              id="cmd-prompt"
              className="rb-select app-prompt"
              type="text"
              list="cmd-prompt-suggestions"
              maxLength={protocol.max_text_chars}
              value={promptText}
              onChange={(e) => setPrompt(e.target.value)}
              data-testid="cmd-prompt"
            />
            <datalist id="cmd-prompt-suggestions">
              {protocol.suggestions.map((x) => (
                <option key={x} value={x} />
              ))}
            </datalist>
            <p className="rb-help app-m0" data-testid="cmd-goal">
              <Icon name="info" />
              {goal === null
                ? t.command.promptHelp
                : goal.scored
                  ? fmt(t.command.goalChecking, { label: goal.label ?? '' })
                  : fmt(t.command.goalNotScored, { reason: goal.reason ?? '' })}
            </p>
          </div>
        ) : (
          <>
            <label className="rb-field">
              <span className="rb-field__label">{t.command.template}</span>
              <select
                className="rb-select"
                value={templateId}
                onChange={(e) => setTemplateId(e.target.value as TemplateId)}
              >
                {config.templates.map((x) => (
                  <option key={x.id} value={x.id}>
                    {t.command.templates[x.id]}
                  </option>
                ))}
              </select>
            </label>
            <label className="rb-field">
              <span className="rb-field__label">{t.command.object}</span>
              <select
                className="rb-select"
                value={activeObject}
                onChange={(e) => setObject(e.target.value as ObjectId)}
              >
                {availableObjects.map((o) => (
                  <option key={o.id} value={o.id}>
                    {t.command.objects[o.id]}
                  </option>
                ))}
              </select>
            </label>
          </>
        )}
        <label className="rb-field">
          <span className="rb-field__label">{t.command.profile}</span>
          <select
            className="rb-select"
            value={profileId}
            onChange={(e) => setProfileId(e.target.value)}
          >
            <option value="">{t.command.profilePick}</option>
            {profiles.map((p) => (
              <option key={p.id} value={p.id} disabled={!p.enabled} title={p.reason}>
                {p.model} · {p.precision}
                {p.enabled ? '' : ` (${t.command.profileBlocked})`}
              </option>
            ))}
          </select>
        </label>
        {chosen && !chosen.boardVerified && (
          <span className="rb-tag rb-tag--warn app-self-start" data-testid="profile-not-on-board">
            <Icon name="warn" size="sm" />
            {t.command.profileNotOnBoard}
          </span>
        )}
        {blockedProfiles.length > 0 && (
          <details className="rb-help app-m0">
            <summary>{fmt(t.command.profileBlockedList, { n: blockedProfiles.length })}</summary>
            <ul className="app-blocked-list">
              {blockedProfiles.map((p) => (
                <li key={p.id}>
                  {p.model} · {p.precision}: {p.reason ?? '—'}
                </li>
              ))}
            </ul>
          </details>
        )}
        {driver === 'reference' && (
          <p className="rb-help app-m0" data-testid="reference-driver">
            <Icon name="info" />
            {t.command.referenceDriver}
          </p>
        )}
        <div className="rb-field">
          <span className="rb-field__label" id="cmd-preview-label">
            {t.command.preview}
          </span>
          <output
            className="rb-preview-cmd"
            aria-labelledby="cmd-preview-label"
            data-testid="cmd-preview"
          >
            {preview}
          </output>
        </div>
        <button
          type="submit"
          className="rb-btn rb-btn--primary rb-btn--lg rb-btn--block"
          aria-disabled={!canSend}
          aria-describedby={reason ? 'cmd-why' : undefined}
        >
          <Icon name="send" />
          {t.command.send}
        </button>
        {reason && (
          <p className="rb-help app-m0" id="cmd-why" data-testid="cmd-reason">
            <Icon name="info" />
            {reason}
          </p>
        )}
        {last && <Lifecycle cmd={last} />}
      </form>
    </section>
  );
}

interface Step {
  key: string;
  cls: '' | 'rb-step--done' | 'rb-step--current' | 'rb-step--failed';
  icon: IconName;
  text: string;
}

function steps(t: Strings, cmd: CommandRecord, lang: 'vi' | 'en'): Step[] {
  const s = t.command.steps;
  const done = (key: string, text: string): Step => ({
    key,
    cls: 'rb-step--done',
    icon: 'check',
    text,
  });
  const current = (key: string, text: string): Step => ({
    key,
    cls: 'rb-step--current',
    icon: 'running',
    text,
  });
  const pending = (key: string, text: string): Step => ({ key, cls: '', icon: 'pending', text });
  const failed = (key: string, text: string): Step => ({
    key,
    cls: 'rb-step--failed',
    icon: 'critical',
    text,
  });
  switch (cmd.phase) {
    case 'sent':
      return [
        current('sent', s.waiting),
        pending('acc', s.accepted),
        pending('run', s.running),
        pending('end', s.done),
      ];
    case 'accepted':
      return [
        done('sent', s.sent),
        current('acc', s.accepted),
        pending('run', s.running),
        pending('end', s.done),
      ];
    case 'running':
      return [
        done('sent', s.sent),
        done('acc', s.accepted),
        current('run', s.running),
        pending('end', s.done),
      ];
    case 'done': {
      const secs = cmd.endedAt
        ? formatNumber((cmd.endedAt - cmd.sentAt) / 1000, 0, lang) + ' s'
        : '';
      return [
        done('sent', s.sent),
        done('acc', s.accepted),
        done('run', s.ran),
        done('end', secs ? fmt(s.doneIn, { s: secs }) : s.done),
      ];
    }
    case 'failed':
      return [
        done('sent', s.sent),
        done('acc', s.accepted),
        done('run', s.ran),
        failed('end', cmd.reason ? fmt(s.failedReason, { reason: cmd.reason }) : s.failed),
      ];
    case 'stopped':
      return [
        done('sent', s.sent),
        done('acc', s.accepted),
        done('run', s.ran),
        { key: 'end', cls: '', icon: 'stop', text: s.stopped },
      ];
    case 'rejected':
      return [done('sent', s.sent), failed('end', s.rejected)];
    case 'noAck':
      return [done('sent', s.sent), failed('end', s.noAck)];
  }
}

function Lifecycle({ cmd }: { cmd: CommandRecord }) {
  const t = useT();
  const lang = useStore((s) => s.lang);
  return (
    <div data-testid="cmd-lifecycle" data-phase={cmd.phase}>
      <ol className="rb-stepper" aria-label={t.command.stepperLabel}>
        {steps(t, cmd, lang).map((st) => (
          <li
            key={st.key}
            className={`rb-step ${st.cls}`}
            aria-current={st.cls === 'rb-step--current' ? 'step' : undefined}
          >
            <Icon name={st.icon} />
            {st.cls === 'rb-step--done' ? (
              <span className="rb-step__text">{st.text}</span>
            ) : (
              st.text
            )}
          </li>
        ))}
      </ol>
      {cmd.phase === 'rejected' && (
        <div className="rb-nack" role="status">
          <strong>{t.command.nackTitle}</strong> {cmd.reason}. {t.command.nackTail}
        </div>
      )}
      {cmd.phase === 'noAck' && (
        <div className="rb-nack" role="status">
          {t.command.noAckText}
        </div>
      )}
    </div>
  );
}
