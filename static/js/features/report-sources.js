// Versioned report export links.
'use strict';

function reportExportUrl(url, version, scope = 'body') {
  const target = new URL(url, window.location.origin);
  if (version) target.searchParams.set('version', String(version));
  target.searchParams.set('scope', scope === 'evidence' ? 'evidence' : 'body');
  return target.pathname + target.search;
}
