'use strict';

const beijingTimeFormatter = new Intl.DateTimeFormat('sv-SE', {
  timeZone: 'Asia/Shanghai',
  dateStyle: 'short',
  timeStyle: 'medium',
});

function parseWorkflowTimestamp(value) {
  if (value instanceof Date) return value.getTime();
  if (typeof value !== 'string') return NaN;
  const raw = value.trim().replace(' ', 'T');
  if (!/^\d{4}-\d{2}-\d{2}(?:T(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/i.test(raw)) return NaN;
  const day = raw.slice(0, 10);
  const midnight = new Date(day);
  if (!Number.isFinite(midnight.getTime()) || midnight.toISOString().slice(0, 10) !== day) return NaN;
  if (raw === day) return midnight.getTime();
  // A stored timestamp with no offset was written by the UTC server.
  return Date.parse(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? raw : `${raw}Z`);
}

function formatBeijingTime(value, { seconds = true, fallback = '' } = {}) {
  const timestamp = parseWorkflowTimestamp(value);
  if (!Number.isFinite(timestamp)) return fallback;
  const formatted = beijingTimeFormatter.format(timestamp);
  return seconds ? formatted : formatted.slice(0, -3);
}
