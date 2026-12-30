// Protected read-only relay for explicitly audited, fixed public evidence.
const robotsParser = require('robots-parser');
const {createHash} = require('node:crypto');
const {evidence: manifest} = require('../evidence_manifest.json');

const UA = 'editais-bot/1.0';
const MAX_ITEM = 2 * 1024 * 1024;
const MAX_TOTAL = 3 * 1024 * 1024;
const sha = body => createHash('sha256').update(body).digest('hex');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function validEntry(entry) {
  if (!entry || !['html', 'pdf'].includes(entry.kind)) return false;
  let u;
  try { u = new URL(entry.url); } catch { return false; }
  if (u.protocol !== 'https:' || u.username || u.password || u.port || u.hash) return false;
  if (entry.source === 'FAPESQ') {
    return u.hostname === 'fapesq.rpp.br' && !u.search &&
      (u.pathname.startsWith('/editais/') ||
       u.pathname === '/noticias/editais-com-prazo-de-submissao-de-propostas-aberto');
  }
  if (entry.source === 'FAPERN') {
    return u.hostname === 'www.fapern.rn.gov.br' &&
      (!u.search && u.pathname.startsWith('/documentos/Editais/') ||
       entry.kind === 'pdf' && u.pathname === '/wp-json/nextcloud/v1/download' &&
       [...u.searchParams.keys()].length === 1 &&
       (u.searchParams.get('filePath') || '').startsWith('FAPERN-GOVRN/Editais/') &&
       !(u.searchParams.get('filePath') || '').split('/').includes('..'));
  }
  return false;
}

async function readPublic(url, limit, accept) {
  try {
    const r = await fetch(url, {method: 'GET', redirect: 'manual', cache: 'no-store',
      headers: {'User-Agent': UA, Accept: accept}, signal: AbortSignal.timeout(12000)});
    const meta = {http: r.status, content_type: r.headers.get('content-type') || ''};
    if (r.status !== 200) { await r.body?.cancel(); return meta; }
    if (Number(r.headers.get('content-length') || 0) > limit) {
      await r.body?.cancel(); return {...meta, error: 'size_limit'};
    }
    const chunks = []; let size = 0;
    for await (const chunk of r.body) {
      size += chunk.length;
      if (size > limit) return {...meta, error: 'size_limit'};
      chunks.push(Buffer.from(chunk));
    }
    return {...meta, body: Buffer.concat(chunks)};
  } catch {
    return {error: 'network_or_read_failure'};
  }
}

async function processKeys(keys, read = readPublic, pause = sleep) {
  let total = 0;
  const policies = new Map(), stopped = new Set(), results = [];
  // One sequential batch: no retries, no redirects and no parallel portal traffic.
  for (const key of keys) {
    const entry = manifest[key];
    const row = {key, source: entry.source, url: entry.url, kind: entry.kind};
    const origin = new URL(entry.url).origin;
    if (stopped.has(origin)) {
      results.push({...row, outcome: 'origin_stopped'}); continue;
    }
    if (!policies.has(origin)) {
      const robotsUrl = origin + '/robots.txt';
      const r = await read(robotsUrl, 512000, 'text/plain');
      if (r.error || ![200,404,410].includes(r.http)) {
        stopped.add(origin);
        results.push({...row, robots_http: r.http || null, outcome: 'policy_unconfirmed'});
        continue;
      }
      let parser = null, delay = 1;
      if (r.http === 200) {
        if (!r.body || !r.content_type.toLowerCase().includes('text/plain') ||
            /<html|<!doctype/i.test(r.body.toString('utf8'))) {
          stopped.add(origin);
          results.push({...row, robots_http: r.http, outcome: 'policy_unconfirmed'}); continue;
        }
        parser = robotsParser(robotsUrl, r.body.toString('utf8'));
        const requestedDelay = Number(parser.getCrawlDelay(UA) || 0);
        if (!Number.isFinite(requestedDelay) || requestedDelay < 0 || requestedDelay > 5) {
          stopped.add(origin);
          results.push({...row, robots_http: r.http, outcome: 'crawl_delay_exceeds_pilot'}); continue;
        }
        delay = Math.max(1, requestedDelay);
      }
      policies.set(origin, {parser, delay, status: r.http});
    }
    const policy = policies.get(origin);
    row.robots_http = policy.status;
    if (policy.parser && policy.parser.isAllowed(entry.url, UA) !== true) {
      stopped.add(origin); results.push({...row, outcome: 'robots_disallowed'}); continue;
    }
    const limit = Math.min(MAX_ITEM, MAX_TOTAL - total);
    if (limit <= 0) { stopped.add(origin); results.push({...row, outcome:'size_limit'}); continue; }
    await pause(policy.delay * 1000);
    const r = await read(entry.url, limit, entry.kind === 'pdf' ? 'application/pdf' : 'text/html');
    row.http = r.http || null;
    row.content_type = r.content_type || '';
    if (r.error || r.http !== 200 || !r.body || !r.body.length) {
      stopped.add(origin); results.push({...row, outcome: r.error || 'http_failure'}); continue;
    }
    const type = row.content_type.toLowerCase();
    const pdf = r.body.subarray(0, 5).toString('ascii') === '%PDF-';
    if (entry.kind === 'pdf' ? !type.includes('application/pdf') || !pdf :
        !type.includes('text/html') || pdf) {
      stopped.add(origin); results.push({...row, outcome:'content_type_mismatch'}); continue;
    }
    total += r.body.length;
    results.push({...row, outcome:'content_observed', bytes:r.body.length,
      sha256:sha(r.body), content_base64:r.body.toString('base64')});
  }
  return results;
}

module.exports = async (req, res) => {
  res.setHeader('Cache-Control', 'no-store, private');
  const query = req.query || {};
  if (req.method !== 'GET' || Object.keys(query).some(k => k !== 'keys') ||
      typeof query.keys !== 'string' || query.keys.length > 140) {
    return res.status(400).json({error:'invalid evidence selector'});
  }
  const keys = query.keys.split(',');
  if (keys.length < 1 || keys.length > 3 || new Set(keys).size !== keys.length ||
      keys.some(k => !Object.hasOwn(manifest,k) || !validEntry(manifest[k]))) {
    return res.status(400).json({error:'unknown or repeated evidence selector'});
  }
  const region = process.env.VERCEL_REGION || null;
  if (region !== 'gru1') return res.status(503).json({region, outcome:'unexpected_region_no_requests'});
  const results = await processKeys(keys);
  // Never log or persist source document bodies, credentials, or generated approval.
  return res.status(200).json({schema_version:1, captured_at:new Date().toISOString(),
    region, mode:'official_evidence_bytes', editorial_validation:false, results});
};
module.exports.processKeys = processKeys;
module.exports.validEntry = validEntry;
