import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  alertResponsibilityText,
  alertStatusText,
  alertTimestamp,
  focusAlertActionField,
  localAlertTimeInput,
} from '../src/operating-alert-state.ts';

const handling = {
  status: 'assigned', assignee: '合成负责人', due_at: '2026-11-30T12:00:00+00:00',
  due_state: 'overdue', deferred_until: null, defer_state: 'none', defer_reason: null,
  resolution_note: null, resolved_event_id: null, resolved_source_sha256: null,
  revision: 2, updated_at: '2026-11-29T12:00:00+00:00', source_current: true,
};
const alert = {
  id: 'synthetic-alert', title: '合成提醒', status: 'active', severity: 'P1',
  detail: '仅使用合成资料。', kind: 'prepare', handling,
};

test('handling labels keep assignment, deferral and source changes distinct', () => {
  assert.equal(alertStatusText(alert), '已指派 · 截止已过');
  assert.equal(alertStatusText({ ...alert, handling: { ...handling, status: 'deferred' } }), '已延后 · 仍未解决');
  assert.equal(alertStatusText({ ...alert, handling: { ...handling, status: 'reopened' } }), '来源已变化 · 重新待核');
  assert.equal(alertStatusText({ ...alert, status: 'resolved' }), '已由记录或人工处理关闭');
});

test('responsibility text names the owner and explicit local deadline', () => {
  const value = alertResponsibilityText(alert);
  assert.match(value, /合成负责人/);
  assert.match(value, /截止/);
  assert.equal(alertResponsibilityText({ ...alert, handling: { ...handling, assignee: null } }), '尚未指派负责人');
});

test('local deadline conversion preserves an explicit future instant and rejects empty values', () => {
  assert.equal(alertTimestamp('2026-11-30T20:00', 'due_at'), new Date('2026-11-30T20:00').toISOString());
  assert.equal(alertTimestamp('2026-11-30T20:00', 'deferred_until'), new Date('2026-11-30T20:00').toISOString());
  assert.throws(() => alertTimestamp('', 'due_at'), /invalid_alert_due_at/);
  const source = new Date('2026-11-30T12:00:00Z');
  const two = value => String(value).padStart(2, '0');
  assert.equal(localAlertTimeInput(source),
    `${source.getFullYear()}-${two(source.getMonth()+1)}-${two(source.getDate())}T${two(source.getHours())}:${two(source.getMinutes())}`);
});

test('action form focus runs synchronously on open without stealing focus from another field in the same form', () => {
  const trigger = { id: 'takeover-trigger' };
  const reason = { id: 'alert-takeover-reason' };
  const form = { contains: node => node === target || node === reason };
  let focused = 0;
  const target = { id: 'alert-takeover-assignee', isConnected: true, form, focus() { focused += 1; } };
  assert.equal(focusAlertActionField(target, trigger), true);
  assert.equal(focused, 1);
  assert.equal(focusAlertActionField(target, reason), false);
  assert.equal(focused, 1);
  assert.equal(focusAlertActionField({ ...target, isConnected: false }, trigger), false);
  assert.equal(focused, 1);
  const componentSource = readFileSync(new URL('../src/operating-alert-handling.tsx', import.meta.url), 'utf8');
  assert.match(componentSource, /useLayoutEffect/);
  assert.doesNotMatch(componentSource, /requestAnimationFrame/);
});
