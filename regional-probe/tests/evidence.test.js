const test = require('node:test');
const assert = require('node:assert/strict');
const {processKeys,validEntry} = require('../api/evidence');
const {evidence} = require('../evidence_manifest.json');
const keys = Object.keys(evidence);
const noSleep = async () => {};
const robots = policy => ({http:200,content_type:'text/plain',body:Buffer.from(policy)});

test('fixed entry allowlist rejects external URLs, credentials, query and traversal',()=>{
  assert.ok(keys.every(k=>validEntry(evidence[k])));
  for(const url of ['https://other.example/editais/a','https://user@fapesq.rpp.br/editais/a','http://fapesq.rpp.br/editais/a','https://fapesq.rpp.br/editais/a?redirect=x'])
    assert.equal(validEntry({source:'FAPESQ',kind:'html',url}),false);
});
test('robots disallow prevents any document access',async()=>{
  let calls=[];
  const read=async url=>{calls.push(url);return robots('User-agent: *\nDisallow: /editais/\nDisallow: /noticias/');};
  const results=await processKeys(keys,read,noSleep);
  assert.equal(calls.length,1);
  assert.equal(results[0].outcome,'robots_disallowed');
  assert.ok(results.slice(1).every(r=>r.outcome==='origin_stopped'));
});
test('HTTP denial stops remaining same-origin requests',async()=>{
  let calls=[];
  const read=async url=>{calls.push(url);return calls.length===1?robots('User-agent: *\nAllow: /'):{http:429};};
  const result=await processKeys(keys,read,noSleep);
  assert.equal(calls.length,2); assert.equal(result[0].outcome,'http_failure');
  assert.ok(result.slice(1).every(r=>r.outcome==='origin_stopped'));
});
test('exact bytes carried by base64 and digest after per-domain pacing',async()=>{
  let delays=[];
  const read=async url=>url.endsWith('/robots.txt')?robots('User-agent: *\nAllow: /\nCrawl-delay: 2'):
    url.endsWith('.pdf')?{http:200,content_type:'application/pdf',body:Buffer.from('%PDF-content')}:
      {http:200,content_type:'text/html; charset=utf-8',body:Buffer.from('<html>edital</html>')};
  const result=await processKeys(keys,read,async ms=>delays.push(ms));
  assert.deepEqual(delays,[2000,2000,2000]);
  assert.ok(result.every(r=>r.outcome==='content_observed'));
  assert.equal(Buffer.from(result[2].content_base64,'base64').toString(),'%PDF-content');
});
test('HTML pretending to be PDF never returns evidence bytes',async()=>{
  const result=await processKeys([keys[2]],async url=>url.endsWith('/robots.txt')?
    robots('User-agent: *\nAllow: /'):{http:200,content_type:'application/pdf',body:Buffer.from('<html>login</html>')},noSleep);
  assert.equal(result[0].outcome,'content_type_mismatch');
  assert.equal(result[0].content_base64,undefined);
});
